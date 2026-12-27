"""Only locally installed, operator-maintained Python is executable. Requests supply data."""

import hashlib
import json
import os
import threading
from pathlib import Path
from uuid import uuid4

from .catalog import Template, default_templates
from .messages import msg

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "pipelines"
ALIASES = dict(
    zip(["003", "001", "007", "002", "004", "005"], [f"{n:02}00" for n in range(1, 7)])
)
BASE = {x["code"]: Template(**x).model_dump() for x in default_templates()}
lock = threading.RLock()


def canonical(code):
    return ALIASES.get(code, code.zfill(4))


def normalize(t):
    code = canonical(t["code"])
    return Template.model_validate(dict(t, code=code, priority=int(code))).model_dump()


def validate_script(src, name):
    import ast

    tree = ast.parse(src, filename=name)
    compile(tree, name, "exec")
    defs = [
        x
        for x in tree.body
        if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x.name == "verify"
    ]
    if (
        len(defs) != 1
        or not isinstance(defs[0], ast.FunctionDef)
        or len(defs[0].args.args) + len(defs[0].args.posonlyargs) != 1
        or any(x is None for x in defs[0].args.kw_defaults)
    ):
        raise ValueError("C006 节点必须定义 verify(ctx)")


def scripts(t):
    folder = PACKS / t["code"]
    sources = []
    for index, n in enumerate(t["nodes"], 1):
        file = folder / f"{index:02}.py"
        if file.is_symlink():
            raise ValueError("linked script")
        if file.is_file():
            src = file.read_text("utf8")
        elif n["check"] != "stage" and not folder.is_dir():
            src = "def verify(ctx):\n    return ctx.builtin(" + repr(n["check"]) + ")\n"
        else:
            raise ValueError("missing node")
        validate_script(src, file.name)
        sources.append(src)
    return sources


def definitions(db):
    with lock, db.conn() as c:
        menu = {}
        errors = {}
        for path in sorted(PACKS.glob("[0-9][0-9][0-9][0-9]/pipeline.json")):
            code = path.parent.name
            try:
                t = Template.model_validate_json(path.read_bytes()).model_dump()
                if t["code"] != code:
                    raise ValueError("code")
                scripts(t)
                menu[code] = t
            except (SyntaxError, ValueError, OSError) as exc:
                errors[code] = "S801 流水线包不可用 · " + type(exc).__name__
        # Retain locally edited 0.6 templates. Factory rows never mask a Git update.
        for key, raw in c.execute(
            "SELECT code,body FROM templates ORDER BY length(code)"
        ):
            try:
                old = Template.model_validate_json(raw).model_dump()
                code = canonical(key)
                if key in BASE and old == BASE[key]:
                    continue
                if code in errors:
                    continue
                item = normalize(old)
                if not item["scope"]:
                    item["scope"] = menu.get(code, {}).get("scope", "")
                menu[code] = item
            except ValueError:
                errors[key] = "S802 本机模板无效"
        db.package_errors = errors
        return dict(sorted(menu.items()))


def save_template(db, c, t):
    item = normalize(t.model_dump())
    code = item["code"]
    if not (PACKS / code).exists() and any(
        n["check"] == "stage" for n in item["nodes"]
    ):
        raise ValueError("先安装该编号的节点脚本")
    scripts(item)
    file = PACKS / code / "pipeline.json"
    if file.is_file():
        base = Template.model_validate_json(file.read_bytes())
        if [n.check for n in base.nodes] != [n["check"] for n in item["nodes"]]:
            raise ValueError("节点类型与本地脚本不符，请一并维护流水线包。")
    if file.is_file() and db.path == (ROOT / "data").resolve():
        tmp = file.with_name(uuid4().hex + ".tmp")
        try:
            tmp.write_text(
                json.dumps(item, ensure_ascii=False, indent=2) + "\n", "utf8"
            )
            os.replace(tmp, file)
        finally:
            tmp.unlink(missing_ok=True)
        c.execute("DELETE FROM templates WHERE code=?", (code,))
        for legacy, target in ALIASES.items():
            if target == code:
                c.execute(
                    "UPDATE templates SET body=? WHERE code=?",
                    (json.dumps(BASE[legacy]), legacy),
                )
    else:
        c.execute(
            "INSERT OR REPLACE INTO templates VALUES(?,?)",
            (code, json.dumps(item, ensure_ascii=False)),
        )
    return item


def pin(db, t):
    from . import benchmark

    with lock:
        sources = scripts(t)
    spec = dict(t)
    spec["review_text"] = {
        k: msg(k)
        for k in (
            "ai.plan",
            "ai.stage_contract",
            "ai.stage",
            "ai.scope",
            "ai.match",
            "ai.judge",
            "ai.visual",
            "ai.review",
        )
    }
    if t["code"] == "0300":
        spec["scoring"] = {k: benchmark.config(db, k) for k in benchmark.DEFAULTS}
    version = hashlib.sha256(
        json.dumps([spec, sources], sort_keys=True).encode()
    ).hexdigest()
    with db.conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO options VALUES (?,?)",
            ("scripts." + version, json.dumps(sources)),
        )
    return dict(spec, version=version)


def execute(db, run, ctx):
    version = run["version"]
    source = db.opt("scripts." + version)[run["at"]]
    module = {}
    exec(
        compile(source, f"{run['code']}/{run['at'] + 1:02}.py@{version[:10]}", "exec"),
        module,
    )
    from .messages import active

    token = active.set({**(active.get() or {}), **run.get("review_text", {})})
    try:
        result = module["verify"](ctx)
    finally:
        active.reset(token)
    if (
        not isinstance(result, dict)
        or type(result.get("passed")) != bool
        or not result.get("reason")
    ):
        raise ValueError("invalid verdict")
    dest = result.get("return_to", run["at"] + 1)
    if type(dest) != int or not 1 <= dest <= run["at"] + 1:
        raise ValueError("invalid rollback")
    return feedback(ctx, result)


def feedback(ctx, result):
    if not result["passed"]:
        import re

        node = ctx.n
        hits = result.get("violations", [])
        if not hits:
            code = re.match(r"^([A-Z]\d{3})\b", result["reason"])
            hits = [{"code": code[1] if code else "C100", "reason": result["reason"]}]
        result["violations"] = hits
        result["resources"] = {
            h["code"]: node["resources"][h["code"]]
            for h in hits
            if h["code"] in node.get("resources", {})
        }
        rejected = {m for h in hits for m in node.get("links", {}).get(h["code"], [])}
        if not rejected and len(node.get("materials", {})) == 1:
            rejected.update(node["materials"])
        result["materials_rejected"] = sorted(rejected)
    return result
