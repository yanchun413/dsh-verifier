import os
import shutil
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright


def test_visual_rejection_and_render_retry():
    chrome = os.getenv("VERIFIER_CHROME") or shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome and os.name == "nt":
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    if not chrome or not Path(chrome).is_file():
        pytest.skip("Chrome unavailable")
    web = Path(__file__).resolve().parents[1] / "web"
    run = dict(id=1, priority=10, name="原型图设计", state="open", at=1, result="FAIL",
               nodes=[dict(name=name) for name in ("需求与风格", "原型渲染", "视觉验收")])
    logs = [
        dict(kind="verify", run=2, step=0, passed=False),
        dict(kind="verify", run=1, step=2, passed=False, rollback=1),
        dict(kind="verify", run=1, step=1, passed=True),
    ]
    group = dict(id=1, title="Hi", current=1, runs=[run], status="active", logs=logs)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page()
        page.route("http://board.test/**", lambda r: r.fulfill(path=web / (r.request.url.split("/")[-1] or "index.html")))
        page.route("http://board.test/view/groups", lambda r: r.fulfill(json={"connected": True}))
        page.route("http://board.test/view/groups/1", lambda r: r.fulfill(json=group))
        page.goto("http://board.test/#groups/1")
        stages = page.locator(".stage")
        expect(stages.locator("small")).to_have_text(["已通过", "执行中", "未通过"])
        expect(page.locator(".stage.fail span")).to_have_text("视觉验收")
        stages.nth(1).click()
        expect(page.locator("#panel")).to_contain_text("「视觉验收」未通过，已退回本节点。")
        expect(page.locator("#panel article")).to_contain_text("PASS")
        page.locator("#close").click()
        group["status"] = "checking"
        page.reload()
        expect(stages.locator("small")).to_have_text(["已通过", "验收中", "未通过"])
        group["status"] = "active"
        run.update(at=2, result="PASS")
        logs.insert(0, dict(kind="verify", run=1, step=1, passed=True))
        page.reload()
        expect(stages.locator("small")).to_have_text(["已通过", "已通过", "执行中"])
        run.update(at=0, result=None)
        logs.insert(0, dict(kind="restart", run=1))
        page.reload()
        expect(stages.locator("small")).to_have_text(["执行中", "等待中", "等待中"])
        browser.close()
