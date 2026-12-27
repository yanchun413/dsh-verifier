import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server import benchmark as b
from server import checks
from server.main import create_app


def test_benchmark(tmp_path, monkeypatch):
    app = create_app(tmp_path / "data")
    db = app.state.engine.store
    c = TestClient(app)
    auth = {"Authorization": "Bearer " + db.opt("plugin")}

    def call(op, status=200, **args):
        r = c.post(
            "/plugin/task/" + op,
            headers=auth,
            json=dict(
                sid="x",
                cwd=str(tmp_path),
                history=[dict(seq=1, id="1", text="分析游戏")],
                **args,
            ),
        )
        assert r.status_code == status, r.text
        return r.json()

    barrier = threading.Barrier(5, timeout=8)

    def answer(cfg, prompt, material, images=(), schema=None, **kw):
        if schema == b.Choice:
            return dict(
                category="游戏",
                genre="塔防",
                imitate=True,
                codes=["007"],
                reason="用户指定",
            )
        if schema == b.Source:
            return dict(
                outcome="running" if "成功" in material["实测"] else "verified_failure",
                reason="实测",
            )
        if schema == checks.Decision:
            return dict(passed="同意" in material["申请与举证"], reason="修改审核")
        assert schema == b.Card and "评分规则" in prompt
        barrier.wait()
        return dict(summary="通过", findings=[], coverage={"动作": "已实现"})

    monkeypatch.setattr(checks, "judge", answer)
    r = call("create", codes=["001"], goal="分析")
    assert r["stage_id"] == "0300.01"
    for i in range(3):
        (tmp_path / "error.log").write_text(str(i))
        r = call("submit", ticket=r["ticket"], note="失败", evidence=["error.log"])
        assert ("alternative" in r) == (i == 2)
    Image.new("RGB", (40, 60), "blue").save(tmp_path / "a.png")
    r = call("submit", ticket=r["ticket"], note="成功", evidence=["a.png"])
    docs = [k + ".md" for k in b.DOCS]
    for d in docs:
        (tmp_path / d).write_text("原文", encoding="utf8")
    r = call("submit", ticket=r["ticket"], evidence=docs)
    assert r["verdict"] == "FAIL" and r["stage_id"] == "0300.02"
    r = call("submit", ticket=r["ticket"], evidence=docs + ["a.png"])
    assert r["stage_id"] == "0300.03" and len(r["scores"]) == 5
    assert call("product_asset", path="a.png")["png"].startswith("iVBOR")
    from server.replay import replay
    import json

    samples = db.path / "node-samples" / "0300" / "02"
    saved = next(
        d
        for d in samples.iterdir()
        if json.loads((d / "output.json").read_text("utf8"))["passed"]
    )
    out = replay(db, "0300", 2, saved.name)
    assert json.loads((out / "output.json").read_text("utf8"))["passed"]
    assert call("product_list")["revision"] == r["revision"]
    call("rollback", 409, ticket=r["ticket"], step=4, note="跳过")
    r = call("rollback", ticket=r["ticket"], step=2, note="修正")
    rev = r["revision"]
    (tmp_path / docs[0]).write_text("修订", encoding="utf8")
    r = call("submit", ticket=r["ticket"], evidence=docs + ["a.png"])
    assert not r["verdict"] == "PASS"
    for decision in ["拒绝", "同意"]:
        r = call(
            "product_change",
            ticket=r["ticket"],
            revision=rev,
            note=decision,
            evidence=[docs[0]],
        )
        assert call("product_read", path=docs[0])["text"] == (
            "原文" if decision == "拒绝" else "修订"
        )
    assert r["revision"] != rev and r["stage_id"] == "0300.03"
    assert len(c.get("/view/products").json()[0]["changes"]) == 2
    monkeypatch.setattr(checks, "inspect_apk", lambda p: dict(package="sample"))
    (tmp_path / "a.apk").write_bytes(b"one")
    for opts in ({}, {"note": "实测", "evidence": ["a.png"]}):
        r = call("submit", ticket=r["ticket"], path="a.apk", **opts)
        assert r["verdict"] == "PASS"
    r = call("submit", ticket=r["ticket"], path=docs[1], evidence=["a.png"])
    assert r["stage_id"] == "0300.06"
    (tmp_path / "a.apk").write_bytes(b"two")
    r = call("submit", ticket=r["ticket"], path="a.apk")
    assert r["stage_id"] == "0300.03"


def test_scoring_limits(tmp_path, monkeypatch):
    db = create_app(tmp_path).state.engine.store

    def run(scores):
        def mock(cfg, prompt, *args, **kwargs):
            i = b.AREAS.index(prompt.split("本次职责：")[-1].splitlines()[0])
            return dict(
                summary="judge",
                findings=[dict(code=str(i), reason="proof", location="G101")],
            )

        monkeypatch.setattr(checks, "judge", mock)
        policy = dict(
            b.STUDY, rules={str(i): [s - 100, "test"] for i, s in enumerate(scores)}
        )
        return b.score_batch(db, "study", policy, [], ({}, []))

    assert run([70, 90, 90, 90, 85])["passed"]
    assert not run([70, 90, 90, 90, 84])["passed"]
    r = run([-5, 200, 110, 110, 110])
    assert not r["passed"] and r["average"] == 105


def test_retry(monkeypatch):
    attempts = []

    def broken(*args, **kwargs):
        attempts.append(1)
        raise b.Unavailable("timeout")

    monkeypatch.setattr(checks, "judge", broken)
    monkeypatch.setattr(b.time, "sleep", lambda _: None)
    with pytest.raises(b.Unavailable):
        b.ask({}, b.Card, "", {})
    assert len(attempts) == 3
