import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import checks
from server.main import create_app


@pytest.fixture
def edit(tmp_path,monkeypatch):
    from server import benchmark
    monkeypatch.setattr(benchmark,"decide",lambda db,u,a,*rest:dict(codes=a.codes,category="APP"))
    c = TestClient(create_app(tmp_path / "data"))
    db = c.app.state.engine.store
    headers = {"Authorization": "Bearer " + db.opt("admin")}

    def save(key, text, status=200):
        revision = c.get("/view/prompts").json()["revision"]
        resp = c.put(
            "/admin/prompts",
            headers=headers,
            json={"id": key, "text": text, "revision": revision},
        )
        assert resp.status_code == status, resp.text[:200]
        return resp.json()

    return c, save, db, headers


def test_originals_and_guardrails(edit):
    c, save, db, headers = edit
    r = c.get("/view/prompts")
    assert (
        r.status_code == 200
        and db.opt("plugin") not in r.text
        and db.opt("admin") not in r.text
    )
    items = {row["id"]: row for row in r.json()["items"]}
    assert len([k for k in items if k.startswith("tool.")]) == 17
    assert len([k for k in items if k.endswith(".task")]) == 65
    assert "P001" in items["preview.pause"]["text"]
    assert "D001" in items["preview.0400.01.ai"]["text"]
    save("dsh.wake", "无占位符", 422)
    save("preview.pause", "不直接修改预览", 422)
    save("0400.01.rule", "D001 缺编号", 422)
    save("M102", "编号缺失", 422)
    save("ai.match", "丢失结构", 422)
    save("dsh.system", " ", 422)
    body = {"id": "tool.submit", "text": "新版提交", "revision": r.json()["revision"]}
    assert c.put("/admin/prompts", json=body).status_code == 401
    assert (
        c.put(
            "/admin/prompts",
            headers=headers | {"Origin": "https://example.com"},
            json=body,
        ).status_code
        == 403
    )
    save("tool.submit", "只交本次材料")
    assert c.put("/admin/prompts", json=body, headers=headers).status_code == 409
    c2 = TestClient(create_app(db.path))

    def submit_text(client):
        return next(
            row["text"]
            for row in client.get("/view/prompts").json()["items"]
            if row["id"] == "tool.submit"
        )

    assert submit_text(c2) == "只交本次材料"
    assert (
        submit_text(TestClient(create_app(db.path.parent / "other"))) != "只交本次材料"
    )


def test_live_rules_errors_wake_and_model(edit, monkeypatch, tmp_path):
    c, save, db, _ = edit
    history = [{"id": "u", "seq": 1, "text": "做记事本"}]
    h = {"Authorization": "Bearer " + db.opt("plugin")}

    def op(name, **args):
        resp = c.post(
            "/plugin/task/" + name,
            headers=h,
            json=dict(sid="demo", cwd=str(tmp_path), history=history, **args),
        )
        assert resp.status_code == 200
        return resp.json()

    save("0400.01.task", "只交本次方案")
    save("0400.01.rule", "D001 缺页面\nD002 缺操作\nD003 缺结果")
    save("ai.plan", "此处不审成品。")
    save("M102", "M102 不收额外证据")
    save("P004", "不把自拟标准交给用户")
    save("dsh.wake", "【DSH Verifier 自动提醒】{flow} 继续 {node}")
    r = op("create", goal="test", codes=["002"])
    assert "只交本次方案" in r["task"] and "D002 缺操作" in r["task"]
    save("0400.01.task", "仅新任务")
    assert "仅新任务" not in op("current")["task"]
    res = c.post(
        "/plugin/pulse",
        headers=h,
        json={
            "sid": "demo",
            "epoch": "a",
            "idle_ms": 180000,
            "running": False,
            "queued": 0,
        },
    )
    assert (
        res.json()["text"]
        == "【DSH Verifier 自动提醒】完整 APP 实现 继续 产品与验收方案"
    )
    result = op("submit", ticket=r["ticket"], evidence=["wrong"])
    assert result["reason"] == "M102 不收额外证据"
    sent = []

    def capture(cfg, rule, material, images=(), *, rules):
        sent.append(checks.system_text(rule, rules))
        return []

    monkeypatch.setattr(checks, "judge", capture)
    (tmp_path / "plan.md").write_text("hello")
    assert op("submit", ticket=result["ticket"], path="plan.md")["verdict"] == "PASS"
    assert "此处不审成品" in sent[0]
    items = {i["id"]: i["text"] for i in c.get("/view/prompts").json()["items"]}
    assert items["preview.0400.01.ai"] == sent[0]
    assert "不把自拟标准交给用户" in items["preview.pause"]


def test_dsh_consumes_saved_text(edit, tmp_path):
    _, save, db, _ = edit
    save("dsh.system", "主对话原文")
    save("tool.submit", "提交原文")
    save("plugin.root", "只支持主对话")
    dest = tmp_path / "plugin"
    dest.mkdir()
    for name in ("package.json", "index.js", "prompts.json"):
        shutil.copyfile(Path("plugin") / name, dest / name)
    (db.path / "plugin.json").write_text(json.dumps({"key": "fixture", "port": 27410}))
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
import {apply} from './plugin/index.js';
import assert from 'node:assert/strict';
globalThis.fetch=async()=>({ok:true,json:async()=>[]});
let cb,stop; const tools={};
apply({tools:{register:t=>tools[t.name]=t},systemPrompt:{getContextOrder:()=>1,context:q=>cb=q.text},on:(_,d)=>stop=d});
assert.equal(cb({agent:{session:{header:{}}}}),'主对话原文');
assert.equal(tools.pipeline_submit.description,'提交原文');
await assert.rejects(tools.pipeline_current.execute({}, {agent:{}}),/只支持主对话/);
stop();
""",
        ],
        cwd=tmp_path,
        check=True,
        timeout=15,
    )
