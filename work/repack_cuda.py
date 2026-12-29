"""Create an onedir CUDA build from the original PyInstaller archive."""
import argparse
import importlib.util
import marshal
import shutil
import struct
import types
import zlib
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

COOKIE = struct.Struct("!8sIIII64s")
ENTRY = struct.Struct("!IIIIBc")
MAGIC = b"MEI\x0c\x0b\x0a\x0b\x0e"
OCR_ENGINE = "rapidocr_onnxruntime.utils.infer_engine"


def carchive(exe):
    marker = exe.rfind(MAGIC)
    magic, size, toc_at, toc_length, version, library = COOKIE.unpack_from(exe, marker)
    start = marker + COOKIE.size - size
    assert magic == MAGIC and version == 312 and start > 0
    position = start + toc_at
    entries = []
    while position < start + toc_at + toc_length:
        size, offset, stored, expanded, compressed, kind = ENTRY.unpack_from(exe, position)
        name = exe[position+ENTRY.size:position+size].split(b"\0", 1)[0].decode()
        assert size >= ENTRY.size and 0 <= offset <= offset + stored <= toc_at
        entries.append((name, kind, exe[start+offset:start+offset+stored], expanded, compressed))
        position += size
    assert position == start + toc_at + toc_length
    return exe[:start], version, library, entries


def safe_target(root, name):
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if not parts or any(part in (".", "..") or ":" in part or "/" in part for part in parts):
        raise ValueError(f"Invalid archive path: {name}")
    return root.joinpath(*parts)


def unpack(data, expanded, compressed):
    content = zlib.decompress(data) if compressed else data
    assert len(content) == expanded
    return content


def patch_ocr_provider(code):
    if code.co_qualname == "OrtInferSession._get_ep_list":
        assert code.co_consts.count("EXHAUSTIVE") == 1
        return code.replace(co_consts=tuple("HEURISTIC" if v == "EXHAUSTIVE" else v for v in code.co_consts))
    return code.replace(co_consts=tuple(patch_ocr_provider(v) if isinstance(v, types.CodeType) else v
                                        for v in code.co_consts))


def rebuild_pyz(pyz, use_gpu):
    assert pyz[:8] == b"PYZ\0" + importlib.util.MAGIC_NUMBER
    source_index = marshal.loads(pyz[struct.unpack_from("!I", pyz, 8)[0]:])
    first_data = min(offset for _, (_, offset, size) in source_index if size)
    result = bytearray(pyz[:first_data])
    index = []
    for name, (kind, offset, size) in source_index:
        if use_gpu and (name == "onnxruntime" or name.startswith("onnxruntime.")):
            continue
        data = pyz[offset:offset+size]
        if use_gpu and name == OCR_ENGINE:
            data = zlib.compress(marshal.dumps(patch_ocr_provider(marshal.loads(zlib.decompress(data)))))
        index.append((name, (kind, len(result), len(data))))
        result.extend(data)
    struct.pack_into("!I", result, 8, len(result))
    result.extend(marshal.dumps(index))
    return bytes(result)


def assemble(header, version, library, entries, output):
    position = 0
    toc = bytearray()
    with output.open("wb") as exe:
        exe.write(header)
        for name, kind, data, expanded, compressed in entries:
            name_field = name.encode() + b"\0"
            size = (ENTRY.size + len(name_field) + 15) & ~15
            toc.extend(ENTRY.pack(size, position, len(data), expanded, compressed, kind))
            toc.extend(name_field.ljust(size - ENTRY.size, b"\0"))
            exe.write(data)
            position += len(data)
        exe.write(toc)
        exe.write(COOKIE.pack(MAGIC, position+len(toc)+COOKIE.size, position, len(toc), version, library))


def copy_member(wheel, member, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with wheel.open(member) as source, target.open("wb") as dest:
        shutil.copyfileobj(source, dest, length=1024*1024)


def export_wheels(wheel_dir, internal):
    names = ("onnxruntime_gpu", "nvidia_cuda_runtime_cu12", "nvidia_cublas_cu12",
             "nvidia_cudnn_cu12", "nvidia_cufft_cu12", "nvidia_nvjitlink_cu12",
             "nvidia_cuda_nvrtc_cu12", "nvidia_curand_cu12", "packaging", "protobuf", "flatbuffers")
    for name in names:
        wheel_path, = wheel_dir.glob(f"{name}-*.whl")
        license_dir = internal / "licenses" / wheel_path.name.split("-cp312")[0].split("-py3")[0]
        with ZipFile(wheel_path) as wheel:
            for member in wheel.infolist():
                path = PurePosixPath(member.filename)
                if member.is_dir():
                    continue
                if path.parts[0] in ("onnxruntime", "packaging", "google", "flatbuffers") and path.name != "onnxruntime_providers_tensorrt.dll":
                    copy_member(wheel, member, safe_target(internal, member.filename))
                elif name.startswith("nvidia_") and path.suffix.lower() == ".dll":
                    target = internal / path.name
                    if target.exists():
                        assert wheel.read(member) == target.read_bytes()
                    else:
                        copy_member(wheel, member, target)
                elif ".dist-info" in path.parts[0] and (path.name in ("LICENSE", "License.txt", "ThirdPartyNotices.txt", "METADATA")
                                                        or "licenses" in path.parts):
                    copy_member(wheel, member, safe_target(license_dir, "/".join(path.parts[1:])))


def compiled_script(name, source):
    return name, b"s", zlib.compress(source), len(source), 1


def build(args):
    header, version, library, source = carchive(args.original.read_bytes())
    args.dest.mkdir(parents=True, exist_ok=False)
    internal = args.dest / "_internal"
    exe_entries = []
    for name, kind, data, expanded, compressed in source:
        if kind == b"b":
            if args.gpu and name.startswith("onnxruntime\\"):
                continue
            content = unpack(data, expanded, compressed)
            if args.gpu and name == r"rapidocr_onnxruntime\config.yaml":
                assert content.count(b"use_cuda: false") == 3
                assert content.count(b"limit_side_len: 736") == 1
                content = content.replace(b"use_cuda: false", b"use_cuda: true")
                content = content.replace(b"limit_side_len: 736", b"limit_side_len: 384")
            target = safe_target(internal, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        elif kind == b"z":
            pyz = rebuild_pyz(unpack(data, expanded, compressed), args.gpu)
            exe_entries.append((name, kind, pyz, len(pyz), 0))
        else:
            assert kind in (b"m", b"s", b"o")
            if name == "advisor":
                source_code = Path("work/cuda_runtime_hook.py").read_text(encoding="utf-8-sig")
                hook = marshal.dumps(compile(source_code, "cuda_runtime_hook.py", "exec"))
                exe_entries.append(compiled_script("cuda_runtime_hook", hook))
            exe_entries.append((name, kind, data, expanded, compressed))
    if args.gpu:
        export_wheels(Path("work/cuda-wheels"), internal)
    suffix = "CUDA" if args.gpu else "CPU"
    exe = args.dest / f"ZZZAuctionAdvisor_MidOnly_{suffix}.exe"
    assemble(header, version, library, exe_entries, exe)
    reread = carchive(exe.read_bytes())[3]
    assert reread == exe_entries
    print(exe.resolve())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--gpu", action="store_true")
    build(parser.parse_args())
