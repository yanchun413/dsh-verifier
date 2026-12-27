"""Trusted operator tools. Never install scripts supplied by a task or run a package at import."""

import hashlib
import os
import re
import tempfile
import zipfile
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import packages
from .catalog import Template

NAME = re.compile(r"(?:[0-9]{2}\.py|README\.md|pipeline\.json)")


def inspect_package(folder):
    manifest = folder / "pipeline.json"
    if manifest.is_symlink():
        raise ValueError("禁止链接")
    item = Template.model_validate_json(manifest.read_bytes())
    if len(item.code) != 4:
        raise ValueError("编号应为四位数字")
    names = ["pipeline.json", "README.md"] + [
        f"{i:02}.py" for i in range(1, len(item.nodes) + 1)
    ]
    for key in names:
        path = folder / key
        if path.is_symlink() or not path.is_file():
            raise ValueError("缺失或不允许的文件 " + key)
        if key.endswith(".py"):
            packages.validate_script(path.read_text("utf8"), key)
    return item, names


def export_package(code, dest):
    if not re.fullmatch("[0-9]{4}", code):
        raise ValueError("无效编号")
    with packages.lock:
        folder = packages.PACKS / code
        item, names = inspect_package(folder)
        if item.code != code:
            raise ValueError("目录与编号不一致")
        with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as z:
            for name in names:
                z.write(folder / name, name)


def install_package(archive, upgrade=False):
    root = packages.PACKS
    with packages.lock, tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(archive) as z:
            entries = z.infolist()
            if len(entries) > 42 or any(
                not NAME.fullmatch(i.filename) or i.file_size > 2**20 for i in entries
            ):
                raise ValueError("只允许模板、说明和节点脚本")
            for i in entries:
                with (stage / i.filename).open("xb") as dst:
                    dst.write(z.read(i))
        item, names = inspect_package(stage)
        if len(names) != len(entries):
            raise ValueError("多余文件")
        dest = root / item.code
        backup = None
        if dest.exists():
            if not upgrade:
                raise ValueError("编号已使用。升级请指定 --upgrade")
            _, old = inspect_package(dest)
            if any(x.name not in old for x in dest.iterdir()):
                raise ValueError("目录含额外文件，禁止覆盖")
            backup = (
                root.parent / "data" / "pack-backups" / (item.code + "-" + uuid4().hex)
            )
            backup.parent.mkdir(exist_ok=True, parents=True)
            os.replace(dest, backup)
        try:
            os.replace(stage, dest)
        except BaseException:
            if backup:
                os.replace(backup, dest)
            raise
        return item.code


class Edit(BaseModel):
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    source: str = Field(min_length=1, max_length=2**20)


def mount(app, admin):
    def locate(code, key):
        if (
            not re.fullmatch("[0-9]{4}", code)
            or not NAME.fullmatch(key)
            or key == "pipeline.json"
        ):
            raise HTTPException(404, "C007 文件未找到")
        path = packages.PACKS / code / key
        if (
            not path.is_file()
            or path.is_symlink()
            or path.resolve().parent != packages.PACKS / code
        ):
            raise HTTPException(404, "C007 只允许已安装包的说明与脚本")
        return path

    @app.get("/admin/source/{code}/{key}", dependencies=admin)
    def read(code: str, key: str):
        with packages.lock:
            raw = locate(code, key).read_bytes()
            return dict(
                source=raw.decode("utf8").replace("\r\n", "\n"),
                sha256=hashlib.sha256(raw).hexdigest(),
            )

    @app.put("/admin/source/{code}/{key}", dependencies=admin)
    def update(code: str, key: str, body: Edit):
        with packages.lock:
            path = locate(code, key)
            if body.sha256 != read(code, key)["sha256"]:
                raise HTTPException(409, "C008 文件已变化，请重新打开后编辑")
            if key.endswith(".py"):
                try:
                    packages.validate_script(body.source, key)
                except (ValueError, SyntaxError) as err:
                    raise HTTPException(
                        422,
                        f"C006 第 {getattr(err, 'lineno', 1)} 行 · 需要可编译的 verify(ctx)",
                    )
            backup = (
                packages.PACKS.parent / "data" / "source-backups" / code / uuid4().hex
            )
            backup.mkdir(parents=True)
            (backup / key).write_bytes(path.read_bytes())
            tmp = path.with_suffix("." + uuid4().hex + ".tmp")
            try:
                tmp.write_bytes(body.source.encode("utf8"))
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
            return read(code, key)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="只安装已人工检查来源可信的代码，节点以本机用户权限执行"
    )
    cmds = parser.add_subparsers(dest="op", required=True)
    export = cmds.add_parser("export")
    export.add_argument("code")
    export.add_argument("file")
    install = cmds.add_parser("install")
    install.add_argument("file")
    install.add_argument("--upgrade", action="store_true")
    args = parser.parse_args()
    if args.op == "export":
        export_package(args.code, args.file)
    else:
        print(install_package(args.file, args.upgrade))
