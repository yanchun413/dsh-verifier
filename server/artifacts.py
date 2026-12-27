"""Static artifact checks. Submitted programs and archives are never run or unpacked."""

import ast
import json
import math
import struct
import zipfile
from pathlib import Path

from .checks import Failure, command, inspect_apk

FORMATS = {
    "web": {".zip"},
    "desktop": {".exe", ".zip"},
    "game": {".zip"},
    "video": {".mp4"},
    "comic": {".mp4"},
    "model": {".obj", ".glb"},
    "cad": {".dxf"},
    "apk": {".apk"},
    "software": {".zip", ".exe", ".apk"},
}


def require(ok, message):
    if not ok:
        raise Failure("B201 " + message)


def pe(data):
    if len(data) < 64 or data[:2] != b"MZ":
        return False
    pos = int.from_bytes(data[60:64], "little")
    if pos < 64 or len(data) < pos + 28 or data[pos : pos + 4] != b"PE\0\0":
        return False
    arch, count, optional, flags, magic = struct.unpack_from("<HH12xHHH", data, pos + 4)
    return (
        arch in (332, 34404, 43620)
        and count > 0
        and flags & 2
        and not flags & 8192
        and magic in (267, 523)
        and len(data) >= pos + 24 + optional + 40 * count
    )


def web_entry(raw):
    try:
        tree = ast.parse(raw)
    except (ValueError, SyntaxError):
        return False
    names = {"FastAPI"} | {
        a.asname or a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "fastapi"
        for a in node.names
        if a.name == "FastAPI"
    }
    return any(
        isinstance(node, ast.Call)
        and (
            getattr(node.func, "id", "") in names
            or getattr(node.func, "attr", "") == "FastAPI"
        )
        for node in ast.walk(tree)
    )


def archive(path, kind):
    try:
        with zipfile.ZipFile(path) as z:
            files = [f for f in z.infolist() if not f.is_dir() and f.file_size]
            require(
                0 < len(files) <= 20000
                and sum(f.file_size for f in files) <= 2 * 1024**3,
                "ZIP 为空或展开规模超限。",
            )
            names = set()
            for f in files:
                name = f.filename.replace("\\", "/").lower()
                require(
                    not name.startswith("/")
                    and ":" not in name
                    and ".." not in name.split("/")
                    and not f.flag_bits & 1
                    and name not in names,
                    "ZIP 存在冲突、越界路径或加密条目。",
                )
                names.add(name)
            require(z.testzip() is None, "压缩包损坏。")
            if kind != "web":
                for f in files:
                    if f.filename.lower().endswith(".exe"):
                        with z.open(f) as src:
                            if pe(src.read(65536)):
                                require(
                                    kind != "game" or len(files) > 1, "游戏包缺少资源。"
                                )
                                return {"Windows入口": f.filename, "文件数": len(files)}
                require(kind == "software", "ZIP 中没有可识别的 Windows EXE。")
            require(
                any(
                    Path(n).name in ("requirements.txt", "pyproject.toml", "pipfile")
                    for n in names
                ),
                "网站缺少依赖清单。",
            )
            for f in files:
                if (
                    f.filename.lower().endswith(".py")
                    and f.file_size <= 2**20
                    and web_entry(z.read(f))
                ):
                    return {"FastAPI入口": f.filename, "文件数": len(files)}
            require(False, "未找到创建 FastAPI 应用的 Python 源码。")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as exc:
        raise Failure("B201 ZIP 损坏或格式不支持。") from exc


def video(path, frames=False):
    flags = ("-protocol_whitelist", "file", "-f", "mov")
    info = json.loads(
        command(
            "ffprobe",
            "-v",
            "error",
            *flags,
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,codec_name:format=duration",
            "-of",
            "json",
            path,
        )
    )
    stream = next(iter(info.get("streams", [])), {})
    duration = float(info.get("format", {}).get("duration", 0))
    require(
        0 < duration < 86400
        and 0 < stream.get("width", 0) * stream.get("height", 0) <= 20000000,
        "缺少有效视频轨道或时长、尺寸无效。",
    )
    for i, fraction in enumerate((0.05, 0.5, 0.9) if frames else (0,)):
        target = path.parent / f"sample-{i}.png"
        command(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-ss",
            str(duration * fraction),
            *flags,
            "-i",
            path,
            "-frames:v",
            "1",
            "-vf",
            "scale='min(960,iw)':-2",
            "-y",
            target,
        )
        require(target.is_file() and target.stat().st_size, "抽帧失败。")
    return dict(stream, seconds=duration)


def geometry(path):
    if path.suffix == ".dxf":
        count = 0
        entities = False
        with path.open(encoding="ascii", errors="replace") as f:
            for raw in f:
                code, tag = raw.strip(), next(f, "").strip()
                if code == "2" and tag == "ENTITIES":
                    entities = True
                if code == "0" and tag == "ENDSEC":
                    entities = False
                if (
                    entities
                    and code == "0"
                    and tag
                    in (
                        "LINE",
                        "POLYLINE",
                        "LWPOLYLINE",
                        "ARC",
                        "CIRCLE",
                        "SPLINE",
                        "INSERT",
                        "ELLIPSE",
                        "3DFACE",
                        "HATCH",
                    )
                ):
                    count += 1
                if code == "0" and tag == "EOF" and count:
                    return {"图元": count}
        require(False, "DXF 缺少实体或结束标记。")
    if path.suffix == ".glb":
        with path.open("rb") as f:
            magic, version, size, length, tag = struct.unpack("<4sIII4s", f.read(20))
            require(
                magic == b"glTF"
                and version == 2
                and size == path.stat().st_size
                and tag == b"JSON"
                and 0 < length <= 16 * 1024**2,
                "GLB 容器无效。",
            )
            doc = json.loads(f.read(length))
            require(
                isinstance(doc, dict)
                and doc.get("meshes")
                and any(
                    "POSITION" in p.get("attributes", {})
                    for m in doc["meshes"]
                    for p in m.get("primitives", [])
                ),
                "GLB 缺少网格顶点。",
            )
            n, tag = struct.unpack("<I4s", f.read(8))
            require(
                tag == b"BIN\0" and n and f.tell() + n <= size,
                "GLB 缺少有效二进制数据。",
            )
            return {"网格": len(doc["meshes"])}
    vertices = faces = maximum = 0
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            cols = line.partition("#")[0].split()
            if cols[:1] == ["v"]:
                require(
                    len(cols) >= 4 and all(math.isfinite(float(v)) for v in cols[1:4]),
                    "OBJ 顶点无效。",
                )
                vertices += 1
            if cols[:1] == ["f"]:
                ids = {int(x.split("/")[0]) for x in cols[1:]}
                require(
                    len(ids) >= 3 and 0 not in ids and min(ids) >= -vertices,
                    "OBJ 面索引无效。",
                )
                maximum = max(maximum, max(ids))
                faces += 1
    require(vertices >= 3 and faces and maximum <= vertices, "OBJ 缺少有效顶点或面。")
    return {"顶点": vertices, "面": faces}


def inspect(path, kind):
    require(path.suffix in FORMATS[kind], "文件类型不符合当前流水线。")
    try:
        if path.suffix == ".apk":
            return inspect_apk(path)
        if path.suffix == ".zip":
            return archive(path, kind)
        if path.suffix == ".exe":
            with path.open("rb") as f:
                require(pe(f.read(65536)), "EXE 缺少有效 PE 文件头。")
            return {"格式": "Windows PE"}
        if path.suffix == ".mp4":
            return video(path)
        return geometry(path)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        struct.error,
        OverflowError,
    ) as exc:
        raise Failure("B201 无法解析文件内部结构。") from exc
