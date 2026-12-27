import json
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient

from server import benchmark, maintenance, packages
from server.main import create_app
from server.replay import replay


def test_edit_pin_archive(tmp_path, monkeypatch):
    folder = tmp_path / "pipelines"
    monkeypatch.setattr(packages, "PACKS", shutil.copytree(packages.PACKS, folder))
    app = create_app(tmp_path / "db")
    db = app.state.engine.store
    client = TestClient(app)
    admin = {"Authorization": "Bearer " + db.opt("admin")}
    plugin = {"Authorization": "Bearer " + db.opt("plugin")}
    endpoint = "/admin/source/0700/01.py"
    assert client.get(endpoint, headers=plugin).status_code == 401
    assert client.get(endpoint).status_code == 401
    assert (
        client.get("/admin/source/0700/pipeline.json", headers=admin).status_code == 404
    )
    before = client.get(endpoint, headers=admin).json()
    old = packages.pin(db, packages.definitions(db)["0700"])
    assert (
        client.put(
            endpoint, headers=admin, json=dict(before, source="def broken")
        ).status_code
        == 422
    )
    new = dict(before, source=before["source"] + "\n# new\n")
    assert client.put(endpoint, headers=admin, json=new).status_code == 200
    assert client.put(endpoint, headers=admin, json=before).status_code == 409
    assert db.opt("scripts." + old["version"])[0] == before["source"]
    assert (
        packages.pin(db, packages.definitions(db)["0700"])["version"] != old["version"]
    )
    dest = tmp_path / "one.zip"
    maintenance.export_package("0700", dest)
    with pytest.raises(ValueError):
        maintenance.install_package(dest)
    maintenance.install_package(dest, True)
    shutil.rmtree(folder / "0700")
    assert len(db.templates()) == 14
    maintenance.install_package(dest)
    assert len(db.templates()) == 15
    with zipfile.ZipFile(dest, "a") as z:
        z.writestr("../x", "bad")
    with pytest.raises(ValueError):
        maintenance.install_package(dest, True)
    assert not (tmp_path / "x").exists()
    assert len(db.templates()) == 15


def test_legacy_capture(tmp_path, monkeypatch):
    app = create_app(tmp_path / "db")
    db = app.state.engine.store
    client = TestClient(app)
    monkeypatch.setattr(
        benchmark, "decide", lambda *a: dict(codes=["0100"], category="APP")
    )

    def call(op, **kw):
        r = client.post(
            "/plugin/task/" + op,
            headers={"Authorization": "Bearer " + db.opt("plugin")},
            json=dict(
                sid="a",
                cwd=str(tmp_path),
                history=[dict(seq=1, id="1", text="示例")],
                **kw,
            ),
        )
        assert r.is_success, r.text
        return r.json()

    first = call("create", codes=["0100"], goal="示例")
    bad = call("submit", ticket=first["ticket"])
    assert bad["violations"][0]["code"] == "M101"
    assert bad["resources"]["M101"]
    doc = tmp_path / "plan.md"
    doc.write_text("# 说明\n" + "演示产品交互流程与界面布局。" * 30, "utf8")
    verdict = call("submit", ticket=bad["ticket"], path="plan.md")
    samples = list((db.path / "node-samples" / "0100" / "01").iterdir())
    assert len(samples) == 2
    sample = next(x for x in samples if (x / "input" / "plan.md").exists())
    doc.unlink()
    run = call("status")
    for latest in (False, True):
        out = replay(db, "0100", 1, sample.name, latest)
        assert json.loads((out / "output.json").read_text("utf8"))["passed"] == (
            verdict["verdict"] == "PASS"
        )
        assert call("status") == run
        assert (sample / "input" / "plan.md").is_file()
    assert len(list((db.path / "node-samples" / "0100" / "01").iterdir())) == 2


def test_program_gate_feedback(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from server.stages import Stage
    from server.journey import Failure

    app = create_app(tmp_path / "db")
    db = app.state.engine.store
    run = dict(
        packages.pin(db, packages.definitions(db)["0700"]), root=str(tmp_path), at=2
    )
    run["nodes"][2]["resources"] = {"A303": "实测截图说明"}
    stage = Stage(db, {}, run, SimpleNamespace(), tmp_path, [])

    def reject(*args):
        raise Failure("A303 缺测试截图")

    monkeypatch.setattr(packages, "execute", reject)
    result = stage.execute()
    assert result["materials_rejected"] == ["M4"]
    assert result["resources"] == {"A303": "实测截图说明"}
    assert result["violations"][0]["code"] == "A303"
