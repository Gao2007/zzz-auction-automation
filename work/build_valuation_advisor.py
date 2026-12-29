"""Build a Windows package or EXE using the explicitly configured version."""
import argparse
import marshal
import msvcrt
from pathlib import Path
from datetime import datetime
import shutil
import subprocess
from tempfile import TemporaryDirectory

from repack_cuda import assemble, carchive, compiled_script, unpack


WORK = Path(__file__).resolve().parent
OUTPUTS = WORK.parent / "outputs"
RUNTIME = OUTPUTS / "ZZZAuctionAdvisor_CUDA"
VERSION_FILE = WORK / "advisor_version.txt"
NAME = "竞拍助手"


def current_release():
    # Only change advisor_version.txt when the user requests a version change.
    major, minor = VERSION_FILE.read_text(encoding="ascii").strip().split(".")
    return int(major), int(minor)


def replace_constants(code, replacements):
    if any(code.co_consts.count(name) != 1 for name in replacements):
        raise ValueError("Expected each build placeholder exactly once")
    return code.replace(co_consts=tuple(
        replacements.get(value, value) if isinstance(value, str) else value
        for value in code.co_consts))


def compiled(name):
    return compile((WORK / f"{name}.py").read_text(encoding="utf-8-sig"), name+".py", "exec")


def build_executable(target, app_name):
    source = RUNTIME / "ZZZAuctionAdvisor_MidOnly_CUDA.exe"
    header, py_version, library, entries = carchive(source.read_bytes())
    entry = next(item for item in entries if item[0] == "advisor")
    codes = {
        "ATTACH_ADVISOR_CODE": marshal.loads(unpack(*entry[2:])),
        "ATTACH_ACTIONS_CODE": compiled("auction_auto_actions"),
        "ATTACH_RUNTIME_CODE": compiled("auction_auto_runtime"),
        "ATTACH_CATALOG_CODE": replace_constants(compiled("auction_catalog"), {"ATTACH_CARDS": (WORK/"original_items.json").read_text(encoding="utf8")}),
        "ATTACH_MODEL_CODE": compiled("auction_valuation"),
        "ATTACH_COLLECTOR_CODE": compiled("auction_collection"),
        # 界面附带署名链接，Bilibili UID 1564743195。
        "ATTACH_OVERLAY_CODE": replace_constants(compiled("auction_overlay"), {"ATTACH_APP_NAME": app_name}),
        "ATTACH_CLOUD_CODE": compiled("auction_cloud"),
        "ATTACH_WAREHOUSE_CODE": compiled("auction_warehouse"),
        "ATTACH_INFERENCE_CODE": compiled("auction_inference"),
        "ATTACH_CURRENT_SEED": (WORK / "catalog_seed.json").read_text(encoding="utf8"),
    }
    wrapper = replace_constants(compiled("auction_valuation_entry"), codes)
    patched = [compiled_script("advisor", marshal.dumps(wrapper)) if item is entry else item for item in entries]
    with TemporaryDirectory(dir=target.parent) as scratch:
        executable = Path(scratch) / target.name
        assemble(header, py_version, library, patched, executable)
        if carchive(executable.read_bytes())[3] != patched:
            raise ValueError("Executable archive verification failed")
        executable.replace(target)


def build_release():
    packer = shutil.which("7z") or Path("C:/Program Files/7-Zip/7z.exe")
    if not Path(packer).is_file():
        raise FileNotFoundError("7-Zip is required for the complete release")
    with (OUTPUTS / ".advisor-release.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        major, minor = current_release()
        version = f"{major}.{minor}"
        app_name = f"{NAME}V{version}"
        release = OUTPUTS / app_name
        with TemporaryDirectory(dir=OUTPUTS) as scratch:
            ready = Path(scratch) / app_name
            ready.mkdir()
            executable = ready / f"{app_name}.exe"
            build_executable(executable, app_name)
            note = ready / "使用说明.txt"
            note.write_text(
                f"{app_name}\n解压全部文件，保持 {executable.name} 与 _internal 位于同一目录。\n"
                "拖动底部的不透明度滑块可在 30% 至 100% 之间调节，松开后自动保存。点击重置恢复 100%。\n"
                "通常直接双击 EXE 启动。若程序提示无法操作，请关闭程序，右键选择「以管理员身份运行」。\n"
                "请保持游戏窗口在前台，不要最小化或遮挡游戏画面。F7 开始自动操作，F8 停止。\n",
                encoding="utf-8-sig",
            )
            archive = ready / f"{app_name}.7z"
            runtime = RUNTIME / "_internal"
            if not runtime.is_dir():
                raise FileNotFoundError(runtime)
            subprocess.run([packer,"a","-t7z","-mx=3","-mmt=4","-bd","-bso0","-bsp0",
                            archive,executable,runtime,note],check=True)
            subprocess.run([packer,"t","-bd","-bso0","-bsp0",archive],check=True)
            backup = None
            if release.exists():
                backup = OUTPUTS / "历史备份" / f"{app_name}-{datetime.now():%Y%m%d-%H%M%S-%f}"
                backup.parent.mkdir(exist_ok=True)
                release.rename(backup)
            try:
                ready.rename(release)
            except OSError:
                if backup is not None:
                    backup.rename(release)
                raise
    return release


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", type=Path, help="Build a single EXE without advancing the version")
    args = parser.parse_args()
    if args.target is None:
        print(build_release())
    else:
        major, minor = current_release()
        build_executable(args.target, f"{NAME}V{major}.{minor}")
        print(args.target.resolve())
