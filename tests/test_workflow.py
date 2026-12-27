from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import checks
from server.main import create_app


def setup(tmp_path):
    app = create_app(tmp_path / "data")
    c = TestClient(app)
    auth = lambda k: {"Authorization": "Bearer " + app.state.engine.store.opt(k)}
    return c, auth("admin"), auth("plugin")


@pytest.fixture
def env(tmp_path, monkeypatch):
    from server import policy,benchmark
    monkeypatch.setattr(benchmark,"decide",lambda db,u,a,*rest:dict(codes=a.codes,category="APP"))

    monkeypatch.setattr(policy, "quiet", lambda cfg: False)
    monkeypatch.setattr(policy, "screen", lambda *args: [])
    c, admin, plugin = setup(tmp_path)
    messages = [{"id": "A", "seq": 3, "text": "制作一个宠物管理应用"}]

    def action(op, code=200, **kw):
        res = c.post(
            "/plugin/task/" + op,
            headers=plugin,
            json=dict(sid="session-1", cwd=str(tmp_path), history=messages, **kw),
        )
        assert res.status_code == code, res.text
        return res.json()

    return c, admin, plugin, messages, action


def test_separation(env):
    c, a, p, _m, op = env
    assert c.get("/admin/groups", headers=p).status_code == 401
    assert c.get("/plugin/watch", headers=a).status_code == 401
    assert (
        c.get(
            "/admin/groups", headers=a | {"origin": "https://example.com"}
        ).status_code
        == 403
    )
    assert len(c.get("/plugin/menu", headers=p).json()) == 15
    assert op("status")["status"] == "empty"
    assert not c.get("/admin/groups", headers=a).json()["groups"]
    result = op("create", codes=["001", "003"], goal="app")
    assert result["run"] == 2 and "rule" not in str(result)
    op("close", 404)
    op("submit", 409, ticket="old")
    op("submit", 422, passed=True)
    assert (
        c.post("/plugin/task/current", headers=p, json={"sid": "other"}).json()[
            "status"
        ]
        == "empty"
    )


def test_pause_add_and_order(env):
    c, a, p, m, op = env
    op("create", codes=["002"], goal="app")
    op("pause", note="需要用户说明")
    assert op("add", codes=["003"], goal="原型")["status"] == "paused"
    assert c.get("/plugin/watch", headers=p).json() == []
    op("resume", 403)
    m.append({"id": "B", "seq": 5, "text": "继续"})
    r = op("sync")
    assert r["run"] == 2
    op("submit", 409, ticket="fake")
    r = c.post(
        "/admin/groups/1/archive", headers=a, json={"note": "人工取消", "run": 2}
    ).json()
    assert r["run"] == 1


def test_three_requests(env, monkeypatch, tmp_path):
    c, a, _p, m, op = env
    op("create", codes=["002"], goal="app")
    op("archive", 409, run=1, note="放弃")
    m.append({"id": "B", "seq": 4, "text": "补充"})

    def failed(*args):
        raise checks.Unavailable("模型超时")

    monkeypatch.setattr(checks, "judge", failed)
    op("archive", 503, run=1, note="test")

    def refuse(config, rule, data):
        assert list(data) == ["流水线", "任务目标", "用户发言", "申请理由"]
        assert data["用户发言"] == [row["text"] for row in m]
        return {
            "passed": False,
            "reason": "没有取消依据",
            "need_user_confirmation": True,
        }

    monkeypatch.setattr(checks, "judge", refuse)
    for n in range(3):
        assert op("archive", run=1, note="说明" + str(n))["remaining"] == 2 - n
    r = op("current")
    op("restart", note="重来", ticket=r["ticket"])
    op("archive", 409, run=1, note="重试")
    c2, _a2, p2 = setup(tmp_path)
    assert (
        c2.post(
            "/plugin/task/archive",
            headers=p2,
            json={"sid": "session-1", "history": m, "run": 1, "note": "重新启动"},
        ).status_code
        == 409
    )
    m.append({"id": "C", "seq": 6, "text": "放弃此应用"})
    monkeypatch.setattr(
        checks, "judge", lambda *args: {"passed": True, "reason": "用户明确放弃"}
    )
    assert op("archive", run=1, note="用户取消")["status"] == "completed"
    assert c.get("/admin/groups/1", headers=a).json()["runs"][0]["state"] == "archived"


def test_rollback(env, tmp_path):
    c, a, _p, _m, op = env
    nodes = [
        {
            "name": "检查" + str(i),
            "task": "交付文本",
            "check": "file",
            "rule": "内部",
            "pattern": str(i),
            "rollback": 1,
        }
        for i in range(3)
    ]
    t = {"code": "006", "name": "独立检查", "priority": 4, "nodes": nodes}
    assert c.put("/admin/templates", headers=a, json=t).is_success
    r = op("create", codes=["006"], goal="文件")

    def submit(r, text):
        (tmp_path / "proof.txt").write_text(text)
        return op("submit", ticket=r["ticket"], path="proof.txt")

    one = submit(r, "0")
    op("submit", 409, ticket=r["ticket"], path="proof.txt")
    two = submit(one, "1")
    failure = submit(two, "1")
    assert failure["node"] == "检查0" and failure["verdict"] == "FAIL"
    assert c.get("/admin/groups/1", headers=a).json()["runs"][0]["passed"] == []
    for i in range(3):
        failure = submit(failure, str(i))
    assert failure["status"] == "completed"
    assert len(c.get("/admin/groups/1", headers=a).json()["logs"]) == 7


def test_wakes(env):
    c, _a, p, _m, op = env
    op("create", codes=["003"], goal="app")

    def pulse(**kw):
        data = {
            "sid": "session-1",
            "running": False,
            "queued": 0,
            "epoch": "1",
            "idle_ms": 120000,
        }
        return c.post("/plugin/pulse", headers=p, json=data | kw).json()

    assert not pulse(idle_ms=119999) and not pulse(queued=1) and not pulse(running=True)
    first = pulse()
    assert first["rpc"] and not pulse()
    c.post(
        "/plugin/receipt",
        headers=p,
        json={"sid": "session-1", "rpc": first["rpc"], "sent": True},
    )
    assert not pulse() and pulse(epoch="2")
    op("pause", note="等用户")
    assert not pulse(epoch="3")


def test_render(tmp_path):
    checks.render("<h1>Test</h1><button>Go</button>", tmp_path)
    assert (tmp_path / "screen-1.png").stat().st_size > 100
    with pytest.raises(checks.Failure):
        checks.render('<h1 style="width:900px">Test</h1>', tmp_path)


def test_integrity(env, tmp_path):
    _c, _a, _p, _m, op = env
    r = op("create", codes=["003"], goal="设计")
    r = op("submit", ticket=r["ticket"], path="../test.md")
    assert r["verdict"] == "FAIL"
    (tmp_path / "a.md").write_text("hello")
    r = op("submit", ticket=r["ticket"], path="a.md")
    assert r["verdict"] == "FAIL"
    (tmp_path / "a.md").write_bytes(Path(__file__).with_name("reading.md").read_bytes())
    r = op("submit", ticket=r["ticket"], path="a.md")
    assert r["verdict"] == "PASS"
    assert op("current")["ticket"] == r["ticket"]


def test_fresh_review_requests(monkeypatch, tmp_path):
    import json

    from PIL import Image

    requests = []

    class Transport:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, headers, json):
            requests.append(json)
            return self

        def raise_for_status(self):
            pass

        def json(self):
            verdict = {
                "passed": len(requests) == 2,
                "reason": "first-rejection" if len(requests) == 1 else "accepted",
            }
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(verdict)
                            if len(requests) < 3
                            else "not-json"
                        }
                    }
                ]
            }

    monkeypatch.setattr(checks.httpx, "Client", Transport)
    file = tmp_path / "test.png"
    Image.new("RGB", (12, 12)).save(file)
    cfg = {"endpoint": "http://localhost/v1", "model": "test", "key": ""}
    assert not checks.judge(cfg, "rule", {"task": "a"}, [file])["passed"]
    assert checks.judge(cfg, "rule", {"task": "a"}, [file])["passed"]
    assert requests[0] == requests[1]
    assert requests[1]["messages"][1]["content"][1]["image_url"]["url"].startswith(
        "data:image/jpeg"
    )
    with pytest.raises(checks.Unavailable):
        checks.judge(cfg, "rule", {})


def test_full_prototype_flow(env, tmp_path, monkeypatch):
    c, a, p, _m, op = env
    decisions = []

    def inspect(cfg, rule, material, images, *, rules):
        decisions.append(len(images))
        return []

    monkeypatch.setattr(checks, "judge", inspect)
    (tmp_path / "plan.md").write_bytes(
        Path(__file__).with_name("reading.md").read_bytes()
    )
    (tmp_path / "index.html").write_bytes(
        Path(__file__).with_name("reading.html").read_bytes()
    )
    r = op("create", codes=["003", "001"], goal="app")
    for path in ("plan.md", "index.html", ""):
        r = op("submit", path=path, ticket=r["ticket"], note="书架")
        assert r["verdict"] == "PASS"
    assert len(decisions) == 1 and 6 <= decisions[0] <= 10 and r["run"] == 2
    from server.replay import replay

    store = c.app.state.engine.store
    saved = next((store.path / "node-samples" / "0100" / "03").iterdir())
    replay(store, "0100", 3, saved.name)
    assert decisions == [decisions[0], decisions[0]]
    group = c.get("/admin/groups/1", headers=a).json()
    assert group["runs"][0]["state"] == "done"
    folder = group["logs"][0]["source"]
    assert c.get(f"/admin/images/{folder}/screen-0.png", headers=p).status_code == 401
    assert c.get(f"/admin/images/{folder}/screen-0.png", headers=a).content.startswith(
        b"\x89PNG"
    )


def test_prototype_rollback_reads_modified_plan(env, tmp_path, monkeypatch):
    c, _, _, _, op = env
    md = tmp_path / "plan.md"
    doc = Path(__file__).with_name("reading.md").read_text("utf8")

    def write_plan(steps):
        md.write_text(
            doc.replace(
                "click 记录进度", "expect 正在读\n" * (steps - 4) + "click 记录进度"
            ),
            encoding="utf8",
        )

    write_plan(6)
    (tmp_path / "index.html").write_bytes(
        Path(__file__).with_name("reading.html").read_bytes()
    )
    counts = []

    def judge(cfg, rule, material, images, *, rules):
        counts.append(len(images))
        return [] if len(images) == 18 else [{"code": "V003", "reason": "缺少结果图"}]

    monkeypatch.setattr(checks, "judge", judge)

    def submit(path):
        return op("submit", path=path, ticket=op("current")["ticket"], note="书架")

    op("create", codes=["003"], goal="书架")
    submit("plan.md")
    assert "journey" not in c.get("/view/groups/1").json()["runs"][0]["passed"][0]
    assert submit("index.html")["verdict"] == "PASS"
    assert submit("")["node"] == "原型渲染"
    md.write_text("invalid", encoding="utf8")
    assert submit("index.html")["verdict"] == "FAIL"
    write_plan(8)
    assert submit("index.html")["verdict"] == "PASS"
    assert submit("")["status"] == "completed"
    assert counts == [14, 18]
    assert not list((tmp_path / "data/evidence").glob("*/*.md"))


def test_legacy_prototype_requires_current_path(env, tmp_path, monkeypatch):
    c, _, _, _, op = env
    (tmp_path / "index.html").write_text("demo")
    (tmp_path / "plan.md").write_bytes(
        Path(__file__).with_name("reading.md").read_bytes()
    )
    op("create", codes=["003"], goal="书架")
    op("submit", path="plan.md", ticket=op("current")["ticket"])
    db = c.app.state.engine.store
    group = db.group(1)
    group["runs"][0].pop("prototype_plan")
    group["runs"][0]["passed"][0]["journey"] = ["expect 旧清单"]
    db.save(group, "update")
    calls = []
    monkeypatch.setattr(
        checks, "render", lambda html, folder, steps, frames: calls.append(steps)
    )

    def send(*files):
        return op(
            "submit", path="index.html", ticket=op("current")["ticket"], evidence=files
        )

    assert "evidence" in send()["reason"]
    assert send("../plan.md")["verdict"] == "FAIL"
    assert send("plan.md", "plan.md")["verdict"] == "FAIL"
    assert send("plan.md")["verdict"] == "PASS"
    assert len(calls) == 1 and len(calls[0]) == 4
    assert db.group(1)["runs"][0]["prototype_plan"] == "plan.md"


def test_admin_pause_and_settings(env):
    c, a, _p, _m, op = env
    op("create", codes=["002"], goal="app")
    assert c.post(
        "/admin/groups/1/pause", headers=a, json={"note": "manual"}
    ).is_success
    op("resume", 403)
    assert c.post("/admin/groups/1/resume", headers=a, json={}).is_success
    assert c.put("/admin/settings", headers=a, json={"idle": 100}).status_code == 422
    assert (
        c.put(
            "/admin/settings", headers=a, json={"endpoint": "http://example.com"}
        ).status_code
        == 422
    )
    config = {
        "key": "hidden-value",
        "model": "m",
        "endpoint": "http://127.0.0.1:8000/v1",
    }
    r = c.put("/admin/settings", headers=a, json=config)
    assert r.json()["has_key"] and "hidden-value" not in r.text
    assert not c.put(
        "/admin/settings", headers=a, json={"endpoint": "https://example.com"}
    ).json()["has_key"]


def test_admin_path_prevails_and_failure_has_screenshot(env, tmp_path):
    c, a, _p, _m, op = env
    template = next(
        t for t in c.get("/admin/templates", headers=a).json() if t["code"] == "0100"
    )
    template["nodes"][1]["steps"] = ["click 记录进度", "expect 不应出现的成功"]
    assert c.put("/admin/templates", headers=a, json=template).is_success
    for name in ("reading.md", "reading.html"):
        (tmp_path / name).write_bytes(Path(__file__).with_name(name).read_bytes())
    r = op("create", codes=["003"], goal="书架")
    r = op("submit", ticket=r["ticket"], path="reading.md")
    r = op("submit", ticket=r["ticket"], path="reading.html")
    assert r["verdict"] == "FAIL" and "第 2 步" in r["reason"]
    log = c.get("/admin/groups/1", headers=a).json()["logs"][0]
    assert log["origin"] == "管理员模板" and log["frames"][-1].endswith("失败")
    assert c.get(f"/admin/images/{log['folder']}", headers=a).json() == [
        f"screen-{i}.png" for i in range(3)
    ]
    assert op("current")["node"] == "原型渲染"


def test_no_ai_does_not_pass_visual(env, tmp_path):
    _c, _a, _p, _m, op = env
    (tmp_path / "plan.md").write_text(
        "## 目标\n测试\n## 操作步骤\n打开\n## 预期结果\n打开主页", encoding="utf8"
    )
    (tmp_path / "index.html").write_text("<h1>home</h1>")
    r = op("create", codes=["003"], goal="app")
    for name in ("plan.md", "index.html"):
        r = op("submit", ticket=r["ticket"], path=name)
        assert r["verdict"] == "PASS"
    op("submit", 503, ticket=r["ticket"], note="首页")
    assert op("current")["ticket"] == r["ticket"]


def test_sleep(env, monkeypatch):
    from server import main

    c, _, p, _m, op = env
    op("create", codes=["003"], goal="app")
    reply = op("sleep", seconds=20, note="等待模拟器")
    due = reply["sleep_until"]

    def wake(**kw):
        q = {
            "sid": "session-1",
            "epoch": "1",
            "running": False,
            "queued": 0,
            "idle_ms": 500,
        }
        return c.post("/plugin/pulse", headers=p, json=q | kw).json()

    assert not wake(idle_ms=900000)
    assert c.get("/plugin/watch", headers=p).json() == []
    monkeypatch.setattr(main, "now", lambda: due + 1)
    assert not wake(queued=1) and not wake(running=True)
    first = wake()
    assert first["rpc"] and not wake()
    c.post(
        "/plugin/receipt",
        headers=p,
        json={"sid": "session-1", "sent": True, "rpc": first["rpc"]},
    )
    assert not wake(epoch="2")
    op("pause", note="等待用户")
    op("sleep", 409, seconds=30, note="暂停")


def test_loopback_view_and_feedback(env):
    c, _, _, _, op = env
    op("create", codes=["002"], goal="test")
    for path in ("groups", "groups/1", "events", "settings", "templates"):
        res = c.get("/view/" + path)
        assert (
            res.is_success and '"ticket":' not in res.text and '"key":' not in res.text
        )
    assert c.post("/admin/groups/1/pause", json={"note": "manual"}).status_code == 401
    for i in range(3):
        assert op("feedback", note="反馈")["remaining"] == 2 - i
    op("feedback", 429, note="反馈")
    assert len(c.get("/view/events?kind=feedback").json()) == 3


def test_pause_gates_and_sleep(env, monkeypatch):
    from server import policy

    c, _, p, m, op = env
    op("create", codes=["002"], goal="test")
    calls = []

    def screen(cfg, rules, users, request):
        calls.append((rules, users, request))
        if request.get("本次申请") == "游戏延迟":
            return [
                {"code": "P001-01", "reason": "实时点击"},
                {"code": "P004", "reason": "自行设定"},
            ]
        return []

    monkeypatch.setattr(policy, "screen", screen)
    monkeypatch.setattr(policy, "quiet", lambda cfg: True)
    assert op("pause", note="等待")["violations"][0]["code"] == "T001" and not calls
    monkeypatch.setattr(policy, "quiet", lambda cfg: False)
    r = op("pause", note="游戏延迟")
    assert (
        "Android Emulator" in r["resources"]["P001-01"][0] and len(r["violations"]) == 2
    )
    assert r["status"] == "active"
    assert op("pause", note="原始问题")["status"] == "paused"
    assert c.get("/plugin/watch?replies=1", headers=p).json()[0]["pausedAt"] == 3
    m.extend({"seq": i, "text": str(i), "id": str(i)} for i in range(4, 32))
    assert op("sync")["status"] == "active"
    op("pause", note="新问题")
    assert [x[0] for x in calls] == [
        policy.PAUSE,
        policy.PAUSE,
        policy.REPEAT,
        policy.PAUSE,
    ]
    assert calls[2][2]["历史已生效申请"] == ["原始问题"]
    assert calls[3][2] == {"本次申请": "新问题"}
    assert len(calls[3][1]) == 20 and calls[3][1][-1] == "31"
    m.append({"seq": 32, "text": "继续", "id": "32"})
    op("sleep", 422, note="等待", seconds=3601)
    for _ in range(2):
        op("sleep", note="相同资源", seconds=3600)
    assert calls[-1][0] == policy.SLEEP


def test_free_evidence_and_final_digest(env, tmp_path, monkeypatch):
    from PIL import Image

    c, _, _, _, op = env
    seen = []

    def judge(cfg, rule, material, images=(), *, rules):
        seen.append((material, len(images)))
        return []

    monkeypatch.setattr(checks, "judge", judge)
    monkeypatch.setattr(checks, "inspect_apk", lambda path: {"pkg": "example.app"})
    (tmp_path / "app.apk").write_bytes(b"example")
    (tmp_path / "plan.md").write_text("private-plan")
    (tmp_path / "report.md").write_text("revised")
    (tmp_path / "actions.log").write_text("launch and interact")
    images = [f"proof{i}.png" for i in range(11)]
    for name in images:
        Image.new("RGB", (40, 40), "blue").save(tmp_path / name)
    op("create", codes=["002"], goal="app")

    def send(path, **kw):
        return op("submit", ticket=op("current")["ticket"], path=path, **kw)

    assert send("plan.md")["verdict"] == "PASS"
    assert "private-plan" not in c.get("/view/groups/1").text
    assert not list((tmp_path / "data/evidence").glob("*/artifact.md"))
    assert send("app.apk")["verdict"] == "PASS"
    assert (
        send("app.apk", note="old-only", evidence=images + ["actions.log"])["verdict"]
        == "PASS"
    )
    assert send("report.md")["verdict"] == "FAIL"
    assert len(seen) == 1
    assert send("report.md", evidence=images)["verdict"] == "PASS"
    assert "old-only" not in str(seen[1]) and "actions.log" not in str(seen[1])
    assert seen[1][1] == 11 and "private-plan" not in str(seen[1])
    (tmp_path / "app.apk").write_bytes(b"other")
    assert send("app.apk")["node"] == "开发与打包"


def test_independent_numbered_branches(env, tmp_path, monkeypatch):
    _, _, _, _, op = env
    calls = []
    hits = []

    def model(cfg, prompt, material, images=(), *, rules):
        calls.append((prompt, material, list(rules)))
        return [{"code": c, "reason": "需要验证的事实-" + c} for c in hits]

    monkeypatch.setattr(checks, "judge", model)
    monkeypatch.setattr(checks, "inspect_apk", lambda path: {"package": "demo"})
    for name in ("plan.md", "demo.apk", "run.log", "report.md", "fresh.txt"):
        (tmp_path / name).write_text(name, encoding="utf8")
    r = op("create", codes=["002"], goal="app")

    def submit(name, **args):
        return op("submit", ticket=op("current")["ticket"], path=name, **args)

    assert "D001" in r["task"] and "V001" not in r["task"]
    assert submit("plan.md", evidence=["run.log"])["action"] == "retry"
    assert not calls
    hits.append("D002")
    assert submit("plan.md")["action"] == "retry"
    hits.clear()
    assert submit("plan.md")["verdict"] == "PASS"
    assert calls[0] == calls[1] and "禁止索要" in calls[0][0]
    assert calls[0][2] == ["D001", "D002", "D003"]
    submit("demo.apk")
    assert submit("demo.apk", evidence=["run.log"])["reason"].startswith("M103")
    assert submit("demo.apk", note="launch", evidence=["run.log"])["verdict"] == "PASS"
    hits.append("A001")
    first = submit("report.md", evidence=["run.log"], note="old-review")
    assert first["action"] == "retry" and first["node"] == "产品验收"
    hits[:] = ["A003"]
    second = submit("report.md", evidence=["fresh.txt"])
    assert second["action"] == "rollback" and second["node"] == "运行验证"
    assert all(
        x not in str(calls[-1])
        for x in ["old-review", "run.log", "plan.md", "需要验证的事实"]
    )
    submit("demo.apk", note="launch", evidence=["fresh.txt"])
    hits[:] = ["A001", "A004", "A003"]
    third = submit("report.md", evidence=["fresh.txt"])
    assert third["node"] == "开发与打包" and len(third["violations"]) == 3
    assert op("current")["stage_id"] == "0400.02"


def test_proof_limits_and_errors(tmp_path):
    from PIL import Image
    from pydantic import ValidationError

    from server.engine import RequestData
    from server.store import Store

    db = Store(tmp_path / "db")
    Image.new("RGB", (5, 6), "red").save(tmp_path / "1.png")
    (tmp_path / "proof.txt").write_text("测" * 600000, encoding="utf8")

    def run(number, extra):
        folder = tmp_path / f"{number}-{extra}"
        folder.mkdir()
        return checks.attachments(
            db, tmp_path, folder, ["1.png"] * number + ["proof.txt"], {}, extra
        )

    assert len(run(180, 0)) == 180
    with pytest.raises(checks.Failure, match="E102"):
        run(181, 0)
    with pytest.raises(checks.Failure, match="600001/600000"):
        run(0, 1)
    RequestData(sid="a", note="字" * 600000, evidence=["x"] * 200)
    with pytest.raises(ValidationError):
        RequestData(sid="a", evidence=["x"] * 201)


def test_upgrade_preserves_custom_and_history(env):
    from server.store import upgrade

    c, _, _, _, op = env
    op("create", codes=["002"], goal="app")
    db = c.app.state.engine.store
    g = db.group(1)
    p = g["runs"][0]
    for n in p["nodes"]:
        n.pop("routes", None)
    p["nodes"][0].update(task="本地自定义", rule="保留")
    db.save(g, "local")
    with db.conn() as conn:
        conn.execute("delete from options where key='upgrade04'")
        upgrade(conn)
        upgrade(conn)
    assert db.group(1) == g
