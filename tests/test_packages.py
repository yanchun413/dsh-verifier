import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server import artifacts, benchmark, checks, packages
from server.journey import Failure
from server.main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(tmp_path / "db")
    db = app.state.engine.store
    c = TestClient(app)
    headers = {"Authorization": "Bearer " + db.opt("plugin")}
    history = [dict(seq=1, id="1", text="做一个应用")]

    def call(op, expect=200, **kw):
        resp = c.post(
            "/plugin/task/" + op,
            headers=headers,
            json=dict(sid="case", cwd=str(tmp_path), history=history, **kw),
        )
        assert resp.status_code == expect, resp.text[:250]
        return resp.json()

    monkeypatch.setattr(
        benchmark, "decide", lambda db, u, a, *rest: dict(codes=a.codes, category="APP")
    )
    return call, db, c, history


def test_versions_and_replacement(client, monkeypatch):
    call, db, c, history = client
    a = {"Authorization": "Bearer " + db.opt("admin")}
    first = call("create", codes=["1500", "0900"], goal="网站与桌面端")
    assert first["decision"]["codes"] == ["0900", "1500"]
    assert first["stage_id"] == "0900.01"
    assert [v["code"] for v in call("status")["pipelines"]] == ["0900", "1500"]
    call("add", 409, codes=["0900"], goal="同类型")
    old = packages.definitions(db)["0900"]
    old["nodes"][0]["task"] = "新规则"
    old["state"] = "disabled"
    assert c.put("/admin/templates", headers=a, json=old).is_success
    assert "新规则" not in call("current")["task"]
    history.append(dict(seq=2, id="2", text="替换网站需求"))
    monkeypatch.setattr(checks, "judge", lambda *args: dict(passed=True, reason="同意"))
    data = dict(run=first["run"], codes=["0900"], note="改变方向", goal="重做")
    call("replace", 409, **data)
    assert first["ticket"] == call("current")["ticket"]
    old["state"] = "enabled"
    assert c.put("/admin/templates", headers=a, json=old).is_success
    new = call("replace", **data)
    assert (
        new["replaced"]
        and "新规则" in new["task"]
        and new["version"] != first["version"]
    )
    assert db.group(1)["runs"][1]["state"] == "archived"
    call("product_list", 404)


def test_isolation(client, tmp_path, monkeypatch):
    call, db, c, _ = client
    packages_copy = tmp_path / "packages"
    shutil.copytree(packages.PACKS, packages_copy)
    monkeypatch.setattr(packages, "PACKS", packages_copy)
    flow = call("create", codes=["0900"], goal="网站")
    (packages_copy / "0900/01.py").write_text("bad syntax !!")
    assert "0900" not in packages.definitions(db) and "1000" in packages.definitions(db)
    monkeypatch.setattr(checks, "judge", lambda *a, **kw: [])
    (tmp_path / "plan.md").write_text("local")
    assert call("submit", path="plan.md", ticket=flow["ticket"])["verdict"] == "PASS"


def test_decision(monkeypatch):
    from types import SimpleNamespace

    menu = {"0700": {"name": "动画", "scope": "代码动画"}}
    monkeypatch.setattr(
        checks,
        "judge",
        lambda *a, **kw: dict(codes=["0700"], category="其他", imitate=True),
    )
    assert benchmark.decide(
        SimpleNamespace(opt=lambda _: {}),
        ["视频"],
        SimpleNamespace(codes=[], goal="动画"),
        menu,
        [],
    )["codes"] == ["0700"]


def test_invalid_files(tmp_path):
    for suffix, kind in (
        ("mp4", "comic"),
        ("exe", "desktop"),
        ("dxf", "cad"),
        ("glb", "model"),
        ("obj", "model"),
        ("zip", "web"),
    ):
        if suffix == "mp4" and not shutil.which("ffprobe"):
            continue
        f = tmp_path / ("junk." + suffix)
        f.write_text("invalid")
        with pytest.raises(Failure):
            artifacts.inspect(f, kind)


@pytest.mark.parametrize("number", range(7, 16))
def test_lifecycle(number, client, tmp_path, monkeypatch):
    code = f"{number:02}00"
    call, db, c, _ = client
    calls = []

    def judge(cfg, rule, material, images=(), **kw):
        calls.append((rule, len(images)))
        return []

    monkeypatch.setattr(checks, "judge", judge)
    flow = call("create", codes=[code], goal="测试交付")

    def submit(path, **kw):
        nonlocal flow
        flow = call("submit", path=path, ticket=flow["ticket"], **kw)
        return flow

    (tmp_path / "plan.md").write_text("目标、步骤、边界", "utf8")
    assert submit("plan.md")["verdict"] == "PASS"
    assert len(calls) == 1 and "只审未开发" in calls[0][0]
    if number in [7, 8]:
        if not shutil.which("ffmpeg"):
            pytest.skip("ffmpeg")
        path = "demo.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=240x320:rate=10",
                "-t",
                "2",
                "-c:v",
                "mpeg4",
                str(tmp_path / path),
            ],
            check=True,
        )
    elif number in [9, 14]:
        path = "src.zip"
        with zipfile.ZipFile(tmp_path / path, "w") as z:
            z.writestr("main.py", "from fastapi import FastAPI\napp=FastAPI()")
            z.writestr("requirements.txt", "fastapi")
    elif number == 10:
        path = "sample.apk"
        if os.getenv("VERIFIER_SAMPLE_APK"):
            shutil.copyfile(os.environ["VERIFIER_SAMPLE_APK"], tmp_path / path)
        else:
            (tmp_path / path).write_bytes(b"mock")
            monkeypatch.setattr(
                artifacts, "inspect_apk", lambda path: dict(package="org.example")
            )
    elif number == 11:
        path = "part.dxf"
        (tmp_path / path).write_text(
            "0\nSECTION\n2\nENTITIES\n0\nLINE\n10\n0\n20\n0\n11\n10\n21\n10\n0\nENDSEC\n0\nEOF\n"
        )
    elif number == 12:
        path = "part.obj"
        (tmp_path / path).write_text("v 0 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\n")
    else:
        exe = Path(os.environ.get("SystemRoot", "/")) / "System32" / "whoami.exe"
        if not exe.is_file():
            pytest.skip("Windows PE fixture")
        path = "dist.zip"
        with zipfile.ZipFile(tmp_path / path, "w") as z:
            z.write(exe, "demo.exe")
            z.writestr("assets/demo.dat", "data")
    built = submit(path)
    assert built["verdict"] == "PASS", built
    assert submit(path)["action"] == "retry" and len(calls) == 1
    for file, color in [("a.png", "red"), ("b.png", "blue")]:
        Image.new("RGB", (80, 40), color).save(tmp_path / file)
    (tmp_path / "ops.txt").write_text("case 1")
    args = dict(note="manual test", evidence=["a.png", "b.png", "ops.txt"])
    assert submit(path, **args)["verdict"] == "PASS"
    assert calls[-1][1] == (5 if number in [7, 8] else 2)
    if number == 9:
        with (tmp_path / path).open("ab") as f:
            f.write(b"x")
        assert submit(path)["action"] == "rollback" and flow["stage_id"] == "0900.02"
        assert submit(path)["verdict"] == "PASS"
        assert submit(path, **args)["verdict"] == "PASS"
    assert submit(path)["status"] == "completed"
    assert list((db.path / "node-samples" / code).glob("*/**/output.json"))

    if number == 9:
        from server.replay import replay

        source = next((db.path / "node-samples" / code / "02").iterdir())
        before = db.group(1), db.logs(1)
        (tmp_path / path).unlink()
        for latest in (False, True):
            out = replay(db, code, 2, source.name, latest)
            assert json.loads((out / "output.json").read_text("utf8"))["passed"]
        assert (db.group(1), db.logs(1)) == before


def test_only_selected_approved_document_visible(client, tmp_path, monkeypatch):
    call, db, c, _ = client
    a = {"Authorization": "Bearer " + db.opt("admin")}
    spec = packages.definitions(db)["0900"]
    spec["nodes"][0]["retain"] = {"unknown": "document"}
    assert c.put("/admin/templates", headers=a, json=spec).status_code == 422
    spec["nodes"][0]["retain"] = {"M1": "document"}
    assert c.put("/admin/templates", headers=a, json=spec).is_success
    first = call("create", codes=["0900", "1500"], goal="网站和桌面端")
    call("product_list", 404)
    (tmp_path / "plan.md").write_text("Current", "utf8")
    monkeypatch.setattr(checks, "judge", lambda *a, **kw: [])
    passed = call("submit", path="plan.md", ticket=first["ticket"])
    assert passed["verdict"] == "PASS"
    (tmp_path / "plan.md").write_text("Draft", "utf8")
    assert call("product_list")["files"] == [{"name": "M1.md", "type": "text"}]
    assert call("product_read", path="M1.md")["text"] == "Current"
    call("product_read", 404, path="plan.md")
    call("rollback", step=1, note="调整", ticket=passed["ticket"])
    call("product_list", 404)
