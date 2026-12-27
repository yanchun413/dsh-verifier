from pathlib import Path

import pytest

from server.catalog import Node
from server.journey import Failure, plan, target


def test_reject_bad_plans():
    good = Path(__file__).with_name("reading.md").read_text(encoding="utf8")
    assert len(plan(good)) == 4
    for step in ("tap 1 2", "shell test", "click 新增", "expect a\n" * 9):
        with pytest.raises(Failure):
            plan(good.replace("expect 读到第 42 页", step))
    with pytest.raises(ValueError):
        Node(
            name="device",
            check="device",
            rule="test",
            task="test",
            rollback=1,
            steps=["tap 10 20;echo"],
        )


NODE = '<node package="demo.app" text="保存" content-desc="确认保存" resource-id="demo.app:id/save" bounds="[10,30][70,90]"/>'


def test_android_visible_target():
    for label in ("保存", "确认保存", "demo.app:id/save"):
        assert target(NODE, "demo.app", label, True) == (40, 60)
    assert not target(NODE, "demo", "保存", True)
    assert not target(NODE, "demo.app", "保", True)
    assert not target(
        '<node enabled="false">' + NODE + "</node>", "demo.app", "保存", True
    )
    with pytest.raises(Failure):
        target(
            "<node>" + NODE + NODE.replace("[10,30]", "[12,30]") + "</node>",
            "demo.app",
            "保存",
            True,
        )
