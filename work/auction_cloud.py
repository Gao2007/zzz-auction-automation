"""Find desktop game windows and isolate an official cloud client's stream."""
import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath
import re
import unicodedata

BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "browser.exe"}
OTHER_APPS = {"codex.exe", "chatgpt.exe", "explorer.exe"}
CHINESE_CLOUD = ("云绝区零",)
ENGLISH_CLOUD = ("cloudzenlesszonezero", "zenlesszonezerocloud")
NATIVE = ("绝区零", "zenlesszonezero")


def compact_title(title):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title)).casefold()


def window_kind(title, image_path=""):
    name = PureWindowsPath(image_path).name.casefold()
    if name in BROWSERS or name in OTHER_APPS:
        return None
    clean = compact_title(title)
    if any(re.fullmatch(re.escape(prefix)+r"(?:客户端|云游戏|游戏窗口|游戏|pc|windows)?", clean)
           for prefix in CHINESE_CLOUD+ENGLISH_CLOUD):
        return "cloud"
    if clean in NATIVE or (any(clean.startswith(prefix) for prefix in NATIVE)
                           and name in {"zenlesszonezero.exe", "zenlesszonezero"}):
        if any(x in image_path.casefold() for x in ("cloud", "云·绝区零", "云绝区零")):
            return "cloud"
        return "native"
    return None


def select_window(candidates, foreground, remembered):
    for hwnd in (foreground, remembered):
        for candidate in candidates:
            if hwnd == candidate[0]:
                return candidate
    return candidates[0] if candidates else (None, None, None)


class GameWindows:
    def __init__(self, mouse):
        self.mouse = mouse
        self.u = mouse.user32
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.u.EnumWindows.argtypes = (self.callback,wintypes.LPARAM)
        self.u.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.u.IsIconic.argtypes = (wintypes.HWND,)
        self.u.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        self.u.GetWindowTextW.argtypes = (wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
        self.u.GetWindowThreadProcessId.argtypes = (wintypes.HWND,ctypes.POINTER(wintypes.DWORD))
        self.k.OpenProcess.argtypes = (wintypes.DWORD,wintypes.BOOL,wintypes.DWORD)
        self.k.OpenProcess.restype = wintypes.HANDLE
        self.k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD))
        self.k.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.paths = {}

    def process_path(self, hwnd):
        pid = wintypes.DWORD()
        self.u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value in self.paths:
            return self.paths[pid.value]
        process = self.k.OpenProcess(0x1000,False,pid.value)
        if not process:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(2048)
            size = wintypes.DWORD(len(buf))
            if not self.k.QueryFullProcessImageNameW(process,0,buf,ctypes.byref(size)):
                return ""
            self.paths[pid.value] = buf.value
            return buf.value
        finally:
            self.k.CloseHandle(process)

    def find(self, remembered=None):
        windows = []
        minimized = []
        @self.callback
        def visit(hwnd, unused):
            if not self.u.IsWindowVisible(hwnd):
                return True
            length = self.u.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            name = ctypes.create_unicode_buffer(length+1)
            self.u.GetWindowTextW(hwnd,name,len(name))
            title = name.value
            cleaned = compact_title(title)
            if any(prefix in cleaned for prefix in NATIVE):
                kind = window_kind(title,self.process_path(hwnd))
                if kind:
                    group = minimized if self.u.IsIconic(hwnd) else windows
                    group.append((hwnd,title,kind))
            return True
        self.u.EnumWindows(visit,0)
        foreground = self.u.GetForegroundWindow()
        foreground = self.u.GetAncestor(foreground,2) if foreground else None
        self.minimized = bool(minimized and not windows)
        return select_window(windows,foreground,remembered)


def aspect_close(w, h, tolerance=0.034):
    return h > 0 and abs(w/h-16/9)/(16/9) <= tolerance


def game_viewport(img):
    """Return a 16:9 stream rectangle inside the client; reject black or ambiguous frames."""
    import numpy as np
    from PIL import Image

    width,height = img.size
    if width < 320 or height < 180:
        return None
    wx = min(320,width)
    hy = max(1,round(wx*height/width))
    small = np.asarray(img.resize((wx,hy),Image.Resampling.BOX))
    brightness = small[:, :, :3].max(axis=2)
    visible = brightness > 29
    if visible.mean() < 0.045 or brightness.max() < 70:
        return None

    # A lower threshold detects dark in-game scenery at the stream edge.
    edge = brightness > 15
    row_density = edge.mean(axis=1)
    col_density = edge.mean(axis=0)
    active_rows = np.flatnonzero(row_density >= 0.10)
    active_cols = np.flatnonzero(col_density >= 0.10)
    if not len(active_rows) or not len(active_cols):
        return None
    left,right = round(active_cols[0]*width/wx), round((active_cols[-1]+1)*width/wx)
    top,bottom = round(active_rows[0]*height/hy), round((active_rows[-1]+1)*height/hy)
    cropped_w,cropped_h = right-left,bottom-top
    bars = max(left,width-right)>=width*0.025 or max(top,height-bottom)>=height*0.025

    if bars and cropped_w >= width*0.70 and cropped_h >= height*0.70 and aspect_close(cropped_w,cropped_h):
        # Restore dark edge pixels without widening into a second viewport.
        target_h = round(cropped_w*9/16)
        target_w = round(cropped_h*16/9)
        if cropped_w/cropped_h > 16/9 and cropped_h < target_h <= height:
            top,bottom = restore_axis(top,bottom,target_h,height,row_density)
        elif cropped_w < target_w <= width:
            left,right = restore_axis(left,right,target_w,width,col_density)
        return (left,top,right,bottom)
    if aspect_close(width,height,0.018):
        return (0,0,width,height)
    return None


def restore_axis(first,last,wanted,total,density):
    start_at = max(0,last-wanted)
    end_at = min(first,total-wanted)
    size = len(density)
    def evidence(start):
        a,b = round(start*size/total),round((start+wanted)*size/total)
        return (float(density[a:b].sum()),-abs(2*start+wanted-first-last))
    start = max(range(start_at,end_at+1),key=evidence)
    return start,start+wanted


def viewport_on_screen(client, box):
    left,top,right,bottom = box
    return {"left":client["left"]+left,"top":client["top"]+top,"width":right-left,"height":bottom-top}


def screen_point(view, x, y):
    local_x = round(x*view["width"]/1280)
    local_y = round(y*view["height"]/720)
    return local_x,local_y,view["left"]+local_x,view["top"]+local_y
