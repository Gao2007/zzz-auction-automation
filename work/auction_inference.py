"""Inference backend selection for the bundled Windows OCR engines."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile

CUDA = "CUDAExecutionProvider"
DML = "DmlExecutionProvider"
CPU = "CPUExecutionProvider"
ROOT = Path(sys.executable).parent
DML_ROOT = Path(getattr(sys,"_MEIPASS",ROOT))/"inference_directml"


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    backend: str
    index: int = 0
    vendor: int = 0

    @property
    def label(self):
        return f"{self.backend} · {self.name}" if self.backend != self.name else self.name


CPU_DEVICE = Device("cpu","CPU","CPU")


class AdapterDescription(ctypes.Structure):
    _fields_ = [
        ("name",wintypes.WCHAR*128),("vendor",wintypes.UINT),("device",wintypes.UINT),
        ("subsystem",wintypes.UINT),("revision",wintypes.UINT),
        ("dedicated_video",ctypes.c_size_t),("dedicated_system",ctypes.c_size_t),
        ("shared_system",ctypes.c_size_t),("luid",ctypes.c_longlong),
    ]


class ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("page_faults", wintypes.DWORD),
        ("peak_working_set", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
        ("peak_paged_pool", ctypes.c_size_t), ("paged_pool", ctypes.c_size_t),
        ("peak_nonpaged_pool", ctypes.c_size_t), ("nonpaged_pool", ctypes.c_size_t),
        ("pagefile", ctypes.c_size_t), ("peak_pagefile", ctypes.c_size_t),
    ]


class VideoMemoryInfo(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in
                ("budget", "usage", "available_reservation", "reservation")]


# IID_IDXGIAdapter3 (645967a4-1392-4310-a798-8053ce3e93fd)
ADAPTER3_GUID = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex(
    "a467596492131043a7988053ce3e93fd"))


def method(pointer,index,result,*arguments):
    vtable = ctypes.cast(pointer,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result,ctypes.c_void_p,*arguments)(vtable[index])


def graphics_adapters():
    try:
        dxgi = ctypes.WinDLL("dxgi")
        make_factory = dxgi.CreateDXGIFactory
        make_factory.argtypes = (ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p))
        make_factory.restype = ctypes.c_long
        guid = (ctypes.c_ubyte*16).from_buffer_copy(bytes.fromhex("ec66717bc721ae44b21ac9ae321ae369"))
        factory = ctypes.c_void_p()
        if make_factory(ctypes.byref(guid),ctypes.byref(factory)) < 0:
            return
        try:
            enum = method(factory,7,ctypes.c_long,wintypes.UINT,ctypes.POINTER(ctypes.c_void_p))
            for index in range(32):
                adapter = ctypes.c_void_p()
                if enum(factory,index,ctypes.byref(adapter)) < 0:
                    break
                try:
                    desc = AdapterDescription()
                    get_desc = method(adapter,8,ctypes.c_long,ctypes.POINTER(AdapterDescription))
                    if get_desc(adapter,ctypes.byref(desc)) >= 0 and desc.vendor not in (0,0x1414):
                        yield index, adapter, desc
                finally:
                    method(adapter,2,wintypes.ULONG)(adapter)
        finally:
            method(factory,2,wintypes.ULONG)(factory)
    except (OSError,AttributeError):
        return


def directml_devices():
    return [Device(f"dml:{index}", desc.name.strip(), "DirectML", index, desc.vendor)
            for index, _, desc in graphics_adapters()]


def process_memory_usage():
    """Return the current working set and dedicated GPU memory in bytes."""
    ram = None
    try:
        kernel = ctypes.WinDLL("kernel32")
        current_process = kernel.GetCurrentProcess
        current_process.restype = wintypes.HANDLE
        memory_info = kernel.K32GetProcessMemoryInfo
        memory_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD)
        memory_info.restype = wintypes.BOOL
        counters = ProcessMemoryCounters()
        counters.size = ctypes.sizeof(counters)
        if memory_info(current_process(), ctypes.byref(counters), counters.size):
            ram = counters.working_set
    except (OSError, AttributeError):
        pass

    dedicated = []
    for _, adapter, desc in graphics_adapters():
        if not desc.dedicated_video:
            continue
        adapter3 = ctypes.c_void_p()
        query_interface = method(adapter, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        if query_interface(adapter, ctypes.byref(ADAPTER3_GUID), ctypes.byref(adapter3)) < 0:
            return ram, None
        try:
            query_memory = method(adapter3, 14, ctypes.c_long, wintypes.UINT, wintypes.UINT,
                                  ctypes.POINTER(VideoMemoryInfo))
            info = VideoMemoryInfo()
            if query_memory(adapter3, 0, 0, ctypes.byref(info)) < 0:
                return ram, None
            dedicated.append(info.usage)
        finally:
            method(adapter3, 2, wintypes.ULONG)(adapter3)
    return ram, sum(dedicated) if dedicated else None


def cuda_devices():
    devices = []
    try:
        driver = ctypes.WinDLL("nvcuda")
        if driver.cuInit(0) != 0:
            return devices
        count = ctypes.c_int()
        if driver.cuDeviceGetCount(ctypes.byref(count)) != 0:
            return devices
        for index in range(min(32,count.value)):
            name = ctypes.create_string_buffer(256)
            if driver.cuDeviceGetName(name,len(name),index) == 0:
                devices.append(Device(f"cuda:{index}",name.value.decode("utf-8","replace"),"CUDA",index,0x10DE))
    except (OSError,AttributeError):
        return []
    return devices


def pick_device(key,devices,saved_name=None):
    if key == "auto":
        return next((x for x in devices if x.backend=="CUDA"),
                    next((x for x in devices if x.backend=="DirectML" and x.vendor==0x1002),
                         next((x for x in devices if x.backend=="DirectML"),CPU_DEVICE)))
    if saved_name:
        backend = key.partition(":")[0]
        candidates = [x for x in devices if x.key.partition(":")[0]==backend and x.name==saved_name]
        if candidates:
            return next((x for x in candidates if x.key==key),candidates[0])
        return CPU_DEVICE
    return next((x for x in devices if x.key==key),CPU_DEVICE)


def read_settings(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data,dict) and isinstance(data.get("device"),str):
            return data
    except (OSError,ValueError):
        pass
    return {"device":"auto"}


class Inference:
    def __init__(self, key=None, settings_path=None):
        self.settings_path = settings_path or ROOT/"inference_settings.json"
        settings = read_settings(self.settings_path) if key is None else {"device":key}
        self.requested = settings["device"]
        self.devices = [CPU_DEVICE,*cuda_devices()]
        if (DML_ROOT/"onnxruntime"/"__init__.py").is_file():
            self.devices.extend(directml_devices())
        self.device = pick_device(self.requested,self.devices,settings.get("name"))
        self.actual = None
        self.fallback = self.requested not in ("auto","cpu") and self.device.backend=="CPU"
        self.dll_directory = None

    def activate(self):
        if self.device.backend == "DirectML":
            sys.path.insert(0,str(DML_ROOT))
            self.dll_directory = os.add_dll_directory(str(DML_ROOT/"onnxruntime"/"capi"))

    def visible_status(self):
        if self.actual is None:
            return f"推理  {self.device.backend} 初始化中"
        if self.fallback:
            return "推理  CPU（所选显卡后端未加载）"
        return f"推理  {self.actual.label}"

    def save(self,key):
        selected = next((x for x in self.devices if x.key==key),None)
        data = {"device": key}
        if selected:
            data["name"] = selected.name
        with NamedTemporaryFile(mode="w",encoding="utf-8",dir=self.settings_path.parent,delete=False) as stream:
            path = Path(stream.name)
            json.dump(data,stream,ensure_ascii=False)
        try:
            path.replace(self.settings_path)
        finally:
            path.unlink(missing_ok=True)

    def restart(self):
        env = dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1")
        subprocess.Popen([sys.executable],cwd=str(ROOT),env=env)

    def install_ocr(self):
        import onnxruntime as ort
        import rapidocr_onnxruntime as package
        from rapidocr_onnxruntime.utils.infer_engine import OrtInferSession

        original_options = OrtInferSession._init_sess_opts
        original_providers = OrtInferSession._get_ep_list
        manager = self

        def options(session,config):
            opts = original_options(config)
            if session.cfg_use_dml:
                opts.enable_mem_pattern = False
                opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            return opts

        def providers(session):
            entries = original_providers(session)
            device_id = str(manager.device.index)
            return [(name,{"device_id":device_id} if name==DML else
                     {**opts,"device_id":device_id} if name==CUDA else opts)
                    for name,opts in entries]

        OrtInferSession._init_sess_opts = options
        OrtInferSession._get_ep_list = providers
        original_ocr = package.RapidOCR

        class DeviceOCR(original_ocr):
            def __init__(self,*args,**kwargs):
                def initialize(backend):
                    supplied = dict(kwargs)
                    for step in ("det","cls","rec"):
                        supplied[step+"_use_cuda"] = backend=="CUDA"
                        supplied[step+"_use_dml"] = backend=="DirectML"
                    super(DeviceOCR,self).__init__(*args,**supplied)
                    return {
                        "det":self.text_det.infer.session.get_providers(),
                        "cls":self.text_cls.infer.session.get_providers(),
                        "rec":self.text_rec.session.session.get_providers(),
                    }

                chosen = manager.device if not manager.fallback else CPU_DEVICE
                expected = {"CUDA":CUDA,"DirectML":DML,"CPU":CPU}[chosen.backend]
                try:
                    active = initialize(chosen.backend)
                    if any(not providers or providers[0]!=expected for providers in active.values()):
                        raise RuntimeError("The requested backend did not initialize on all OCR models")
                except Exception:
                    if chosen.backend=="CPU":
                        raise
                    active = initialize("CPU")
                    chosen = CPU_DEVICE
                    manager.fallback = True
                self.active_providers = active
                manager.actual = chosen

        package.RapidOCR = DeviceOCR
