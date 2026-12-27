"""Prompt editor. No model calls, chat contents or credentials in previews."""

import hashlib
import os
import re
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import checks, packages, policy
from .catalog import Template, default_templates
from .engine import report, require
from .messages import DEFAULTS, VARIABLE, active, msg, read_overrides
from .store import encode


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=100)
    revision: str = Field(max_length=64)
    text: str = Field(max_length=12000)


FACTORY = {packages.canonical(p["code"]): p for p in default_templates()}


def preview(templates):
    items = []

    def add(key, name, text):
        items.append(
            {
                "id": "preview." + key,
                "name": name,
                "text": text,
                "section": "完整指令",
                "effect": "由已保存的原文实时拼接，用户数据不在预览中。",
            }
        )

    for flow in templates:
        code = flow["code"]
        for i, n in enumerate(flow["nodes"]):
            label = f"{code}.{i + 1:02d} · {n['name']}"
            p = dict(
                flow,
                id=1,
                state="open",
                goal="",
                ticket="",
                at=i,
                prototype_plan="{path}",
            )
            r = report({"runs": [p], "pause": ""})
            add(
                f"{code}.{i + 1:02d}.dsh",
                label + " · DSH",
                r["task"] + "\n" + r["limits"],
            )
            if (
                n["check"] in ("visual", "review")
                or n["check"] == "stage"
                and n["routes"]
                or (n["check"] == "plan" and (code == "0400" or n.get("routes")))
            ):
                instruction, rules = checks.node_instructions(n)
                add(
                    f"{code}.{i + 1:02d}.ai",
                    label + " · AI",
                    checks.system_text(instruction, rules),
                )
    for key, name, group in [
        ("pause", "暂停审核", policy.PAUSE),
        ("repeat", "重复暂停", policy.REPEAT),
        ("sleep", "重复休眠", policy.SLEEP),
    ]:
        add(key, name, checks.system_text(msg("ai.gate"), policy.resolve(group)))
    add("archive", "归档审核", checks.system_text(msg("ai.archive")))
    return items


def inventory(db):
    items = []
    templates = db.templates()
    for key, row in DEFAULTS.items():
        effect = "下次请求生效"
        if key == "dsh.system":
            effect = "下次组装 DSH 主对话提示时生效"
        elif key.startswith("tool."):
            effect = "DSH 重新加载插件后生效"
        elif key.startswith("plugin."):
            effect = "插件下次生成提示时生效"
        items.append(dict(row, id=key, text=msg(key), effect=effect))
    for p in templates:
        code = p["code"]
        defaults = FACTORY.get(code, {}).get("nodes", [])
        for i, n in enumerate(p["nodes"]):
            source = (
                defaults[i]
                if i < len(defaults)
                and defaults[i]["name"] == n["name"]
                and defaults[i]["check"] == n["check"]
                else {}
            )
            for field, label in [
                ("task", "提交要求"),
                (
                    "rule",
                    "审核规则"
                    if n.get("routes") or n["check"] in ("review", "visual")
                    else "程序检查说明",
                ),
            ]:
                items.append(
                    {
                        "id": f"{code}.{i + 1:02d}.{field}",
                        "name": f"{p['name']} · {n['name']} · {label}",
                        "section": "流水线节点",
                        "default": source.get(field),
                        "text": n[field],
                        "effect": "仅用于新建流水线。已有任务保留创建时的模板。",
                        "routes": n.get("routes", {}) if field == "rule" else {},
                    }
                )
    revision = hashlib.sha256(encode([items, templates]).encode()).hexdigest()
    return {"revision": revision, "items": items + preview(templates)}


def validate(key, text, source):
    require(text.strip(), "原文不能为空", 422)
    require(
        sorted(VARIABLE.findall(source)) == sorted(VARIABLE.findall(text)),
        "请保留原文的动态变量及数量",
        422,
    )
    prefix = re.match(r"^(?:[A-Z]\d{3} |【DSH Verifier 自动提醒】)", source)
    if prefix:
        require(text.startswith(prefix[0]), "请保留开头的 " + prefix[0], 422)
    if key in ("ai.match", "ai.judge"):
        for block in re.findall(r"\{(?:[^{}]|\{[^{}]*\})*\}", source):
            require(block in text, "请保留 JSON 输出格式", 422)


def mount(app, db, admin):
    lock = packages.lock

    @app.get("/view/prompts")
    @app.get("/admin/prompts", dependencies=admin)
    def prompts():
        return inventory(db)

    @app.put("/admin/prompts", dependencies=admin)
    def update(change: Edit):
        with lock, db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            saved = read_overrides(db.path)
            active.set(saved)
            current = inventory(db)
            require(
                change.revision == current["revision"],
                "原文已有更新，请复制草稿后刷新核对",
                409,
            )
            key = change.id
            row = next((r for r in current["items"] if r["id"] == key), None)
            require(row and "default" in row, "请选择可编辑的原文", 422)
            text = change.text
            validate(key, text, row["text"])
            if key in DEFAULTS:
                overrides = saved.copy()
                if text == row["default"]:
                    overrides.pop(key, None)
                else:
                    overrides[key] = text
                tmp = db.path / f".prompts-{uuid4().hex}.tmp"
                try:
                    tmp.write_text(encode(overrides), encoding="utf8")
                    os.replace(tmp, db.path / "prompts.json")
                finally:
                    tmp.unlink(missing_ok=True)
                active.set(overrides)
            else:
                code, index, field = key.split(".")
                flow = packages.definitions(db)[code]
                n = flow["nodes"][int(index) - 1]
                n[field] = text
                try:
                    result = Template.model_validate(flow)
                except ValidationError as exc:
                    raise HTTPException(422, exc.errors()[0]["msg"]) from exc
                packages.save_template(db, c, result)
            c.commit()
            return inventory(db)
