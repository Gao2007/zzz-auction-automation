import ctypes
from ctypes import wintypes
from functools import wraps
from math import hypot, sin, pi
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

from auction_cloud import GameWindows, game_viewport, screen_point, viewport_on_screen
from auction_warehouse import read_bid_rejection, read_coin_reward, read_dialog
from auction_auto_actions import (
    BUY_PICK, CLUE_OPEN, CLUE_PAGE_ATTEMPTS, CLUE_CLOSE_RETRY_SECONDS,
    OFFSET_BY_SHAPE, REGIONS, SIZE, ActionTiming, Planner, buy_button_region, ocr_labels,
)


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM),
    ]


class KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class InputPayload(ctypes.Union):
    _fields_ = [("mouse", MouseInput), ("keyboard", KeyboardInput)]


class Input(ctypes.Structure):
    _anonymous_ = ("payload",)
    _fields_ = [("type", wintypes.DWORD), ("payload", InputPayload)]


def cursor_path(start,target):
    x,y = start
    tx,ty = target
    dx,dy = tx-x,ty-y
    distance = hypot(dx,dy)
    if distance < 12:
        return [target],0.0
    duration = min(0.23,0.06+distance/9200)
    steps = max(5,round(duration/0.012))
    arc = min(22,distance*0.09)
    path = []
    for i in range(1,steps+1):
        u = i/steps
        ease = u*u*(3-2*u)
        bend = arc*sin(pi*ease)
        point = round(x+dx*ease-dy*bend/distance),round(y+dy*ease+dx*bend/distance)
        path.append(point)
    path[-1] = target
    return path,duration/steps


class WindowsClicks:
    def __init__(self, advisor):
        self.advisor = advisor
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        self.user32.SetForegroundWindow.restype = wintypes.BOOL
        self.blocked_reason = ""
        self.user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user32.GetAncestor.restype = wintypes.HWND
        self.user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        self.user32.WindowFromPoint.restype = wintypes.HWND
        self.user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        self.user32.GetAsyncKeyState.restype = ctypes.c_short
        self.user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
        self.user32.SendInput.restype = wintypes.UINT
        self.user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
        self.user32.SetCursorPos.restype = wintypes.BOOL
        self.user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self.user32.GetCursorPos.restype = wintypes.BOOL
        assert ctypes.sizeof(Input) == 40

    def start_pressed(self):
        return self.user32.GetAsyncKeyState(0x76) < 0

    def stop_pressed(self):
        return self.user32.GetAsyncKeyState(0x77) < 0

    def foreground(self, hwnd):
        fg = self.user32.GetForegroundWindow()
        return bool(hwnd and fg and self.user32.GetAncestor(fg, 2) == self.user32.GetAncestor(hwnd, 2))

    def activate(self, hwnd):
        return bool(hwnd and (self.foreground(hwnd) or self.user32.SetForegroundWindow(hwnd)))

    def root_under(self, x, y):
        hwnd = self.user32.WindowFromPoint(wintypes.POINT(x, y))
        return self.user32.GetAncestor(hwnd, 2) if hwnd else None

    def frame_matches(self, img, x, y, local_x, local_y, price=False, checkbox=False, hover=False):
        import numpy as np
        from PIL import Image

        radius = 7 if checkbox else 14
        width = max(4, round(img.width*(108 if price else radius)/1280))
        height = max(4, round(img.height*radius/720))
        if not (width <= local_x < img.width-width and height <= local_y < img.height-height):
            return False
        expected = img.crop((local_x-width, local_y-height, local_x+width, local_y+height))
        with self.advisor.MSS() as capture:
            current = capture.grab(dict(left=x-width, top=y-height, width=2*width, height=2*height))
        actual = Image.frombytes("RGB", current.size, current.bgra, "raw", "BGRX")
        scale = (96 if price else 16, 16)
        actual_pixels = np.asarray(actual.resize(scale), dtype=np.int16)
        expected_pixels = np.asarray(expected.resize(scale), dtype=np.int16)
        delta = np.abs(actual_pixels - expected_pixels).reshape(16, scale[0]//16, 16, 3)
        limit = 8 if checkbox else (20 if hover else 13)
        return float(delta.mean(axis=(0, 2)).max()) <= limit

    def click(self, hwnd, rect, img, action, view=None, deadline=None):
        self.blocked_reason = ""
        if self.stop_pressed():
            self.blocked_reason = "F8 已停止"
            return False
        if not self.foreground(hwnd):
            self.blocked_reason = "请将游戏切到前台"
            return False
        bounds = self.advisor.client_rect(hwnd)
        view = view or rect
        if rect != bounds or img.size != (view["width"], view["height"]):
            self.blocked_reason = "窗口位置变动，等待下一帧"
            return False
        local_x, local_y, x, y = screen_point(view, action.x, action.y)
        if self.root_under(x, y) != self.user32.GetAncestor(hwnd, 2):
            self.blocked_reason = "按钮被挡住，请移动浮窗"
            return False
        if not self.frame_matches(img, x, y, local_x, local_y):
            self.blocked_reason = "画面已变动，等待下一帧"
            return False
        def guard_matches():
            if action.price_check:
                px,py,sx,sy = screen_point(view,*action.price_check)
                if not self.frame_matches(img,sx,sy,px,py,price=True):
                    self.blocked_reason = "报价已变动，等待重新识别"
                    return False
            for point in action.guard_points:
                px,py,sx,sy = screen_point(view,*point)
                if not self.frame_matches(img,sx,sy,px,py,checkbox=not action.key):
                    self.blocked_reason = ("弹窗已变动" if action.token and action.token[0] in {"reward_claim","bid_rejected"}
                                           else "线索页已变动" if action.key else "藏品勾选状态已变动")
                    return False
            return True

        if not guard_matches():
            return False
        if action.key == "Esc":
            if not self.foreground(hwnd) or self.stop_pressed():
                self.blocked_reason = "游戏焦点已变动"
                return False
            if deadline is not None and monotonic() >= deadline:
                return False
            self.send_pair(
                Input(1, InputPayload(keyboard=KeyboardInput(0, 0x01, 0x08, 0, 0))),
                Input(1, InputPayload(keyboard=KeyboardInput(0, 0x01, 0x0A, 0, 0))),
            )
            return True
        if not self.move_cursor(hwnd,x,y):
            return False
        if (not self.foreground(hwnd) or self.root_under(x,y) != self.user32.GetAncestor(hwnd,2)
                or self.advisor.client_rect(hwnd) != rect or self.stop_pressed()):
            self.blocked_reason = "游戏焦点或位置已变动"
            return False
        if not self.frame_matches(img,x,y,local_x,local_y,hover=True) or not guard_matches():
            self.blocked_reason = self.blocked_reason or "移动期间画面已变动"
            return False
        self.send_pair(
            Input(0, InputPayload(mouse=MouseInput(0, 0, 0, 2, 0, 0))),
            Input(0, InputPayload(mouse=MouseInput(0, 0, 0, 4, 0, 0))),
        )
        return True

    def move_cursor(self, hwnd, x, y):
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            self.blocked_reason = "无法读取当前鼠标位置"
            return False
        last = (point.x,point.y)
        path,delay = cursor_path(last,(x,y))
        for dest in path:
            if self.stop_pressed() or not self.foreground(hwnd) or self.user32.GetAsyncKeyState(1) < 0:
                self.blocked_reason = "已暂停鼠标移动"
                return False
            if (not self.user32.GetCursorPos(ctypes.byref(point))
                    or hypot(point.x-last[0],point.y-last[1])>5):
                self.blocked_reason = "检测到手动移动鼠标"
                return False
            if not self.user32.SetCursorPos(*dest):
                self.blocked_reason = "系统拒绝移动鼠标"
                return False
            last = dest
            if delay:
                sleep(delay)
        if not self.user32.GetCursorPos(ctypes.byref(point)) or hypot(point.x-x,point.y-y)>4:
            self.blocked_reason = "鼠标未到达目标"
            return False
        return True

    def send_pair(self, down, up):
        for event in (down, up):
            ctypes.set_last_error(0)
            if self.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
                raise OSError(ctypes.get_last_error(), "Windows 未接受游戏输入")
            if event is down:
                sleep(0.110 if event.type == 1 else 0.055)


def capture_labels(parser, image, ocr):
    labels = []

    def trace(crop, *args, **kwargs):
        result = ocr(crop, *args, **kwargs)
        shape = getattr(crop, "shape", ())
        if len(shape) >= 2:
            offset = OFFSET_BY_SHAPE.get((shape[1], shape[0]))
            if offset:
                labels.extend(ocr_labels(result[0], *offset))
        return result

    return parser(image, trace), labels


def more_labels(img, ocr, stage, region=None):
    import numpy as np

    region = region or REGIONS[stage]
    img = img if img.size == SIZE else img.resize(SIZE)
    result, _ = ocr(np.array(img.crop(region)))
    return list(ocr_labels(result, *region[:2]))


def proposal(planner, image, ocr, state, advice, ctx, labels, engine):
    def clue_rank(clue):
        ev = advice.get("ev") or {}
        score, _ = engine.score_clue(clue["text"], "miyabi", ev)
        cap = engine.clue_max_bid(score, "mid", clue.get("cur_bid") or 0,
                                  clue.get("next_bid") or 0, ev.get("ev_total") or 0,
                                  state.get("spent") or 0)
        return score, cap

    action = planner.choose(state, advice, ctx, labels, clue_rank)
    stage = state["stage"]
    if action or stage not in REGIONS or (not planner.authorized and stage != "settle"):
        return action
    if planner.wait_reason.startswith("待同步"):
        region = CLUE_OPEN
    elif stage == "buy" and (pick := BUY_PICK.search(advice.get("headline",""))):
        index = int(pick[1])-1
        if not 0 <= index < len(state.get("clues") or []):
            return None
        region = buy_button_region(index)
    elif stage == "clue_bid":
        if planner.wait_reason == "没有低于上限的线索":
            return None
        region = (935, 245, 1200, 595)
    elif stage == "final_bid":
        if planner.wait_reason:
            return None
        region = REGIONS[stage]
    else:
        region = REGIONS[stage]
    added = more_labels(image, ocr, stage, region=region)
    return planner.choose(state, advice, ctx, [*labels, *added], clue_rank)


class MatchBudget:
    def __init__(self, target=60):
        self.target = target
        self.count = 0
        self.seen = set()

    def start(self, target):
        if not 1 <= target <= 999:
            raise ValueError("match count must be between 1 and 999")
        if self.count >= self.target or target != self.target:
            self.count = 0
        self.target = target

    def complete(self, match_id):
        if not match_id or match_id in self.seen or self.count >= self.target:
            return False
        self.seen.add(match_id)
        self.count += 1
        return self.count >= self.target


class Controller:
    def __init__(self, advisor):
        self.mouse = WindowsClicks(advisor)
        self.windows = GameWindows(self.mouse)
        self.source_kind = None
        self.image_view = None
        self.lock = Lock()
        self.enabled = False
        self.planner = Planner()
        self.focus = None
        self.frame = None
        self.last_action = 0
        self.timing = ActionTiming()
        self.match_budget = MatchBudget()
        self.keep_red = True
        self.finish_warehouse = False
        self.status = ""
        self.ui = None
        self.observed_supported = False
        self.start_was_pressed = False

    def disable(self, message=""):
        with self.lock:
            self.disable_locked(message)

    def disable_locked(self, message):
        self.enabled = False
        self.planner = Planner()
        self.frame = None
        self.timing.reset()
        self.finish_warehouse = False
        self.status = message

    def complete_action(self, planner, action):
        planner.committed(action)
        self.last_action = monotonic()
        self.timing.reset()
        if self.finish_warehouse and action.label in {"入库后继续","放入仓库","确认竞拍硬币"}:
            self.status = "正在收尾，奖励确认后停止"
        else:
            self.status = "已按 Esc，等待线索页关闭" if action.key else f"已点击{action.label}"

    def close_clue_page(self, planner, hwnd, rect, img, view, action):
        # Recheck the visible record tabs before each Esc without waiting for another OCR pass.
        deadline = monotonic() + 1.8
        while planner.clue_close_attempts < CLUE_PAGE_ATTEMPTS:
            if not self.mouse.click(hwnd, rect, img, action, view=view, deadline=deadline):
                return
            self.complete_action(planner, action)
            if (planner.clue_close_attempts >= CLUE_PAGE_ATTEMPTS
                    or monotonic() + CLUE_CLOSE_RETRY_SECONDS >= deadline):
                return
            sleep(CLUE_CLOSE_RETRY_SECONDS)

    def stop_at_batch_boundary(self, stage):
        if self.finish_warehouse and stage not in {"settle","warehouse_pick","reward_claim","bid_rejected","other"}:
            self.disable(f"已完成 {self.match_budget.target} 场，自动停止")
            return True
        return False

    def watch_settlements(self, logger_type):
        original_flush = logger_type._flush

        @wraps(original_flush)
        def flush(logger, img, settle):
            result = original_flush(logger, img, settle)
            if (logger.settle_saved and logger.tier == "mid" and
                    not logger.vip_latched and not logger.non_miyabi_latched):
                with self.lock:
                    if self.enabled and self.match_budget.complete(logger.match_id):
                        self.finish_warehouse = True
                        self.status = "正在完成最后一场结算"
            return result

        logger_type._flush = flush

    def attach(self, advisor):
        self.watch_settlements(advisor.MatchLogger)
        original_find = advisor.find_game_window
        original_rect = advisor.client_rect
        original_parse = advisor.vision.parse_screen
        original_update = advisor.MatchLogger.update
        original_advise = advisor.strategy.ValuationEngine.advise
        original_init = advisor.OverlayUI.__init__
        original_pause = advisor.OverlayUI.toggle_pause
        original_close = advisor.OverlayUI.close

        @wraps(original_find)
        def find():
            hwnd, title, kind = self.windows.find(self.focus)
            if self.focus != hwnd or self.source_kind != kind:
                self.focus = hwnd
                self.source_kind = kind
                self.frame = None
                self.image_view = None
                self.planner = Planner()
                self.observed_supported = False
                with self.lock:
                    self.timing.reset()
            if self.ui is not None:
                self.ui.game_minimized = self.windows.minimized
            if self.enabled and not hwnd:
                self.status = "游戏已最小化，请还原窗口" if self.windows.minimized else "未找到绝区零或云端窗口"
            return hwnd, title

        def post_match_dialog(state, stream, ocr):
            if state["stage"] in {"other","lobby","settle","stage_popup"}:
                reward = read_coin_reward(stream,ocr,more_labels)
                if reward:
                    return reward
            if state["stage"] in {"other","settle"}:
                dialog = read_dialog(stream,ocr,more_labels)
                if dialog:
                    return dialog
            return state

        @wraps(original_parse)
        def parse(img, ocr):
            hwnd = self.focus
            cloud = self.source_kind == "cloud"
            rect = original_rect(hwnd)
            view = rect
            stream = img
            self.image_view = None
            if cloud:
                box = game_viewport(img)
                if box is None or rect is None:
                    self.frame = None
                    with self.lock:
                        self.timing.reset()
                    return {"stage":"other","round_num":0,"board":None,"board_occluded":True,
                            "source_window":"cloud",
                            "capture_issue":"等待云端游戏画面，建议切换至 16:9 或全屏"}
                stream = img.crop(box) if box != (0,0,*img.size) else img
                view = viewport_on_screen(rect,box)
                self.image_view = (img,stream)
            start = monotonic()
            rejection = read_bid_rejection(stream,ocr,more_labels)
            if not self.enabled or not self.mouse.foreground(hwnd):
                self.frame = None
                state = rejection or post_match_dialog(original_parse(stream,ocr),stream,ocr)
                if cloud:
                    state["source_window"] = "cloud"
                if self.mouse.foreground(hwnd) and state["stage"] == "lobby":
                    self.observed_supported = state.get("lobby_tier") == "mid" and state.get("lobby_agent") == "miyabi"
                if self.enabled and not self.mouse.foreground(hwnd):
                    with self.lock:
                        self.timing.reset()
                    self.status = "请将游戏切到前台"
                return state
            planner = self.planner
            if rejection:
                state, labels = rejection, []
            else:
                state, labels = capture_labels(original_parse,stream,ocr)
                state = post_match_dialog(state,stream,ocr)
            if cloud:
                state["source_window"] = "cloud"
            if state["stage"] == "lobby":
                self.observed_supported = state.get("lobby_tier") == "mid" and state.get("lobby_agent") == "miyabi"
            self.frame = (state, labels, stream, ocr, hwnd, rect, view, start, planner)
            return state

        @wraps(original_update)
        def update(logger,img,state,advice):
            mapped = self.image_view
            source = mapped[1] if mapped and mapped[0] is img else img
            return original_update(logger,source,state,advice)

        @wraps(original_advise)
        def advise(engine, state, *args, **kwargs):
            if self.enabled and state["stage"] == "buy":
                kwargs["ui_ctx"] = self.planner.purchase_context(state, kwargs.get("ui_ctx") or {})
            if state["stage"] == "warehouse_pick":
                advice = dict(headline="藏品入库", detail="正在核对红色藏品" if self.keep_red else "等待点击「下一步」",
                              color="#66d9ef", ev=None)
            elif state["stage"] == "reward_claim":
                advice = dict(headline="竞拍硬币到账",detail=f"获得 {state['reward_amount']:,} 竞拍硬币",
                              color="#66d9ef",ev=None)
            elif state["stage"] == "bid_rejected":
                reason = state["rejection_reason"]
                advice = dict(headline=reason, detail="关闭提示后重新读取拍卖页面", color="#66d9ef", ev=None)
            else:
                advice = original_advise(engine,state,*args,**kwargs)
            if issue := state.get("capture_issue"):
                if self.enabled:
                    self.status = issue
                return dict(advice, headline="等待读取游戏画面", detail=issue)
            frame, self.frame = self.frame, None
            if frame is None or frame[0] is not state or not self.enabled:
                return advice
            ctx = dict(kwargs.get("ui_ctx") or {},keep_red=self.keep_red)
            if self.stop_at_batch_boundary(state["stage"]):
                return advice
            _, labels, img, ocr, hwnd, rect, view, start, planner = frame
            try:
                if not self.mouse.foreground(hwnd):
                    with self.lock:
                        self.timing.reset()
                    return advice
                action = proposal(planner, img, ocr, state, advice, ctx, labels, engine)
                if action is None or rect is None:
                    with self.lock:
                        self.timing.reset()
                    if not planner.authorized and state["stage"] not in {"warehouse_pick","reward_claim","bid_rejected","settle"}:
                        self.status = "等待新贵场·星见雅大厅"
                    elif planner.wait_reason:
                        self.status = planner.wait_reason
                    elif state["stage"] == "matching":
                        self.status = "正在匹配"
                    elif state["stage"] == "final_bid":
                        self.status = "等待可确认的报价"
                    else:
                        self.status = "等待可操作按钮"
                    return advice
                with self.lock:
                    if not self.enabled or self.planner is not planner or (self.ui is not None and self.ui.paused):
                        return advice
                    now = monotonic()
                    delay = self.timing.remaining(action, now, self.last_action)
                    if delay > 0:
                        if action.amount and state["stage"] in {"buy", "clue_bid"}:
                            self.status = f"{action.label}，等待 {delay:.1f} 秒"
                        return advice
                    max_age = (1.25 if state["stage"] == "final_bid" and action.amount
                               else (3.5 if action.amount else 8.0))
                    if now-start > max_age:
                        self.status = "画面已过期，等待下一帧"
                        return advice
                    if action.key == "Esc":
                        self.close_clue_page(planner, hwnd, rect, img, view, action)
                    elif self.mouse.click(hwnd, rect, img, action, view=view):
                        self.complete_action(planner,action)
                    elif self.mouse.blocked_reason:
                        self.status = self.mouse.blocked_reason
            except Exception:
                import traceback
                try:
                    report = Path(advisor.RUNTIME_DIR) / "auto_error.log"
                    with report.open("a", encoding="utf-8") as stream:
                        traceback.print_exc(file=stream)
                except OSError:
                    pass
                self.disable("点击失败，请查看 auto_error.log")
            return advice

        @wraps(original_init)
        def init(ui, *args, **kwargs):
            original_init(ui, *args, **kwargs)
            self.ui = ui
            root = ui.root
            compact = hasattr(ui, "automation_controls")
            if compact:
                control, limit_text, limit_entry, progress, auto_status = ui.automation_controls
                limit_text.set(str(self.match_budget.target))
                if hasattr(ui,"keep_red_control"):
                    red_choice,red_button = ui.keep_red_control
                    red_choice.set(self.keep_red)
                    red_button.configure(command=lambda: setattr(self,"keep_red",bool(red_choice.get())))
            else:
                toolbar = next(child for child in root.winfo_children() if isinstance(child, advisor.tk.Frame))
                budget_row = advisor.tk.Frame(root, bg="#242830", padx=8, pady=3)
                budget_row.pack(fill="x", after=toolbar)
                advisor.tk.Label(budget_row, text="完成", bg="#242830", fg="#cccccc").pack(side="left")
                limit_text = advisor.tk.StringVar(value=str(self.match_budget.target))
                limit_entry = advisor.tk.Spinbox(budget_row, from_=1, to=999, width=4, textvariable=limit_text)
                limit_entry.pack(side="left", padx=4)
                progress = advisor.tk.Label(budget_row, text="", bg="#242830", fg="#93d8b7")
                progress.pack(side="left", padx=4)

            def start(activate):
                if ui.paused:
                    self.status = "请先恢复助手运行"
                    return
                try:
                    target = int(limit_text.get())
                    if not 1 <= target <= 999:
                        raise ValueError
                except ValueError:
                    self.status = "请输入 1–999 场"
                    return
                hwnd, _ = find()
                if not hwnd and self.windows.minimized:
                    self.status = "请先还原游戏，再开启自动"
                    return
                with self.lock:
                    self.match_budget.start(target)
                    self.enabled = True
                    self.planner = Planner()
                    self.planner.authorized = self.observed_supported
                    self.timing.reset()
                    self.status = "正在识别拍卖界面" if hwnd else "未找到绝区零窗口"
                if activate and hwnd and not self.mouse.activate(hwnd):
                    self.status = "请将游戏切到前台"

            def toggle():
                if self.enabled:
                    self.disable()
                else:
                    start(activate=True)

            if compact:
                control.configure(command=toggle)
            else:
                control = advisor.tk.Button(
                    toolbar, command=toggle, relief="flat", borderwidth=0, padx=6,
                    bg="#242830", activebackground="#242830")
                control.pack(side="right")

            def refresh():
                pressed = self.mouse.start_pressed()
                if self.mouse.stop_pressed() and self.enabled:
                    self.disable("F8 已停止")
                elif self.enabled and self.ui.paused:
                    self.disable("已暂停")
                elif pressed and not self.start_was_pressed and not self.enabled and self.mouse.foreground(self.focus):
                    start(activate=False)
                self.start_was_pressed = pressed
                if self.enabled:
                    text = f"自动：{self.status or '运行中'}"
                    color = "#ffdc75"
                else:
                    text = "开启自动（F7 开始 / F8 停止）" if not self.status else f"开启自动（{self.status}）"
                    color = "#66d9ef"
                if compact:
                    text = "停止自动" if self.enabled else "开启自动"
                    control.configure(text=text)
                    auto_status.configure(text=self.status or "F7 开始 · F8 停止")
                    progress.configure(text=f"{self.match_budget.count}/{self.match_budget.target} 局")
                else:
                    if control.cget("text") != text:
                        control.configure(text=text, fg=color)
                    progress.configure(text=f"场后停止自动 · 已完成 {self.match_budget.count}/{self.match_budget.target} 场")
                limit_entry.configure(state="disabled" if self.enabled else "normal")
                root.after(100, refresh)

            refresh()

        @wraps(original_pause)
        def pause(ui, *args, **kwargs):
            if self.enabled:
                self.disable("已暂停")
            return original_pause(ui, *args, **kwargs)

        @wraps(original_close)
        def close(ui, *args, **kwargs):
            self.disable()
            return original_close(ui, *args, **kwargs)

        advisor.OverlayUI.toggle_pause = pause
        advisor.OverlayUI.close = close
        advisor.find_game_window = find
        advisor.MatchLogger.update = update
        advisor.vision.parse_screen = parse
        advisor.strategy.ValuationEngine.advise = advise
        advisor.OverlayUI.__init__ = init


def offline(advisor, paths):
    from dataclasses import asdict
    from PIL import Image

    result = []
    Controller(advisor).attach(advisor)
    ocr = advisor.RapidOCR()
    engine = advisor.strategy.ValuationEngine()
    for path in paths:
        with Image.open(path) as opened:
            img = opened.convert("RGB")
        planner = Planner()
        planner.authorized = True
        state, labels = capture_labels(advisor.vision.parse_screen, img, ocr)
        ctx = dict(settle_saved=True)
        advice = engine.advise(state, [], agent_mode="miyabi", max_round=5, tier="mid", ui_ctx=ctx)
        action = proposal(planner, img, ocr, state, advice, ctx, labels, engine)
        result.append({
            "file": Path(path).name, "stage": state["stage"], "headline": advice["headline"],
            "action": asdict(action) if action else None,
            "bids": state.get("bids"), "my_bid": state.get("my_bid"),
            "bid_step": state.get("bid_step"), "cap": (advice.get("ev") or {}).get("max_bid"),
            "timer": state.get("timer"), "bid_quota": state.get("bid_quota"), "wait": planner.wait_reason,
            "matched_buttons": [asdict(label) for label in labels if label.text in
                                {"最低出价", "确认出价", "下一步", "竞价", "记录", "表格"}],
        })
    return result
