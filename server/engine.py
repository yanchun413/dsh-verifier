import json
import threading
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import benchmark, checks, packages, policy
from .catalog import MAX_PATHS, MAX_TEXT
from .messages import msg
from .stages import Stage
from .store import current, live, now, status


class Message(BaseModel):
    id: str = Field(min_length=1, max_length=180)
    text: str = Field(max_length=250000)
    seq: int = Field(ge=0)


class RequestData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sid: str = Field(min_length=1, max_length=180)
    title: str = Field(default="", max_length=500)
    cwd: str = ""
    history: list[Message] = Field(default_factory=list)
    revision: str = ""
    remove: list[str] = Field(default_factory=list, max_length=200)
    step: int = 0
    codes: list[str] = Field(default_factory=list, max_length=128)
    goal: str = Field(default="", max_length=3000)
    note: str = Field(default="", max_length=MAX_TEXT)
    evidence: list[str] = Field(default_factory=list, max_length=MAX_PATHS)
    replace_evidence: bool = False  # 0.3 callers only. Fresh evidence is always used.
    path: str = Field(default="", max_length=1024)
    ticket: str = ""
    run: int = 0
    seconds: int = Field(default=0, ge=0, le=3600)


def require(ok, message, code=409):
    if not ok:
        raise HTTPException(code, message)


def report(g, db=None):
    if not g:
        return {"status": "empty"}
    res = {
        "status": status(g),
        "pause": g["pause"],
        "sleep_until": g.get("sleep_until", 0),
        "pending": [{"id": x["id"], "name": x["name"]} for x in live(g)],
    }
    p = current(g)
    if p:
        n = p["nodes"][p["at"]]
        task = n["task"]
        if n.get("routes"):
            task += msg("dsh.rule") + n["rule"]
        elif n["check"] != "file":
            task += " " + n["rule"]
        if (
            p["code"] in ("003", "0100")
            and n["check"] == "prototype"
            and not n["steps"]
        ):
            path = p.get("prototype_plan")
            task += msg("dsh.reread", path=path) if path else msg("dsh.path")
        res.update(
            run=p["id"],
            version=p.get("version", "legacy")[:12],
            goal=p["goal"],
            node=n["name"],
            task=task,
            stage_id=f"{p['code']}.{p['at'] + 1:02d}",
            checks="程序预检 → AI"
            if (
                n.get("routes")
                or n["check"] in {"visual", "review"}
                or (p["code"] in ("002", "0400") and n["check"] == "plan")
            )
            else "程序",
            limits=msg("dsh.limits"),
            routes={
                code: p["nodes"][dest - 1]["name"]
                for code, dest in n.get("routes", {}).items()
            },
            ticket=p["ticket"],
            last=p.get("feedback", ""),
        )
        if n.get("materials"):
            res["materials"] = n["materials"]
            res["links"] = n["links"]
            res["retain"] = n.get("retain", "none")
        if p.get("decision"):
            res["decision"] = p["decision"]
        if p["code"] in ("007", "0300"):
            res.update(benchmark.describe(p), revision=g.get("product", ""))
            if n["check"] in {"study", "compare", "obtain"}:
                res["checks"] = "程序预检 → AI"
            if db and n["check"] in {"study", "compare"}:
                spec = benchmark.config(db, n["check"], p)
                res["task"] += " " + spec["delivery"]
                if n["check"] == "study":
                    res["documents"] = spec[
                        "game" if p["decision"]["category"] == "游戏" else "app"
                    ]
                    if g.get("product"):
                        res["task"] = (
                            "用 product_change 修订当前资料，复核时仅提交 ticket。"
                        )
    return res


def renew(p):
    p["ticket"] = uuid4().hex


def select(g, rid):
    p = next((p for p in live(g) if p["id"] == rid), None)
    require(p, msg("T110"))
    return p


def recent(messages):
    return messages[:1] + messages[-19:] if len(messages) > 20 else messages


def evidence(p, history):
    messages = [m.model_dump() for m in history if m.seq >= p["origin"]["seq"]]
    saved = p["history"]
    require(
        messages
        and messages[0] == p["origin"]
        and messages[-1]["seq"] >= saved[-1]["seq"],
        msg("T111"),
    )
    visible = {m["seq"]: m for m in messages}
    require(
        all(
            visible.get(m["seq"]) == m
            for m in saved
            if len(messages) < 20 or m["seq"] >= messages[1]["seq"]
        ),
        msg("T112"),
    )
    p["history"] = recent(messages)
    return p["history"]


def user_text(history):
    return [m.text for m in recent(history)]


class GateMixin:
    def gate(self, g, p, stage, rules, users, request):
        hits = self.evaluate(
            g,
            p,
            lambda: policy.screen(self.store.opt("settings"), rules, users, request),
        )
        return self.audit(g, p, stage, hits)

    def audit(self, g, p, stage, hits):
        verdict = policy.decision(hits)
        self.store.save(
            g,
            "gate",
            run=p["id"],
            flow=p["name"],
            name=stage,
            message=verdict["reason"],
            **verdict,
        )
        if hits:
            return report(g, self.store) | verdict | {"stage": stage, "verdict": "FAIL"}

    def resume_on_reply(self, g, a):
        if (
            g
            and g.get("pause")
            and not g.get("admin_pause")
            and a.history
            and a.history[-1].seq > g["pause_seq"]
        ):
            g["pause"] = ""
            self.store.save(g, "resume", message=msg("engine.162"))


class Engine(GateMixin):
    def __init__(self, store):
        self.store = store
        self.locks = WeakValueDictionary()
        self.lock_guard = threading.Lock()
        self.checking = {}

    def action(self, op, a, admin=False):
        with self.lock_guard:
            lock = self.locks.setdefault(a.sid, threading.Lock())
        require(lock.acquire(False), msg("T113"))
        try:
            return self._act(op, a, admin)
        finally:
            lock.release()

    def _act(self, op, a, admin):
        db = self.store
        require(op == "submit" or len(a.note) <= 4000, msg("T102"), 422)
        g = db.group(a.sid)
        require(
            all(x.seq < y.seq for x, y in zip(a.history, a.history[1:]))
            and len({x.id for x in a.history}) == len(a.history),
            msg("T114"),
        )
        if not admin and op not in (
            "resume",
            "feedback",
            "current",
            "status",
            "product_list",
            "product_read",
            "product_asset",
        ):
            self.resume_on_reply(g, a)
        if op in ("current", "status", "sync"):
            value = report(g, self.store)
            if g and op == "status":
                value["pipelines"] = [
                    dict(
                        run=r["id"],
                        code=packages.canonical(r["code"]),
                        name=r["name"],
                        state=r["state"],
                        version=r.get("version", "legacy")[:12],
                        nodes=[
                            dict(
                                name=n["name"],
                                state="passed"
                                if i < r["at"]
                                else "archived"
                                if r["state"] == "archived"
                                else ("paused" if g["pause"] else "current")
                                if r == current(g) and i == r["at"]
                                else "waiting",
                            )
                            for i, n in enumerate(r["nodes"])
                        ],
                    )
                    for r in sorted(
                        g["runs"],
                        key=lambda x: (packages.canonical(x["code"]), x["id"]),
                    )
                ]
            return value
        if op in ("product_list", "product_read", "product_asset"):
            active_run = current(g) if g else None
            require(active_run, "本流水线无已通过的可读资料。", 404)
            if packages.canonical(active_run["code"]) == "0300":
                revision = g.get("product")
            else:
                revision = next(
                    (
                        entry["retained"]
                        for entry in reversed(active_run["passed"])
                        if entry.get("retained")
                    ),
                    None,
                )
            require(revision, "本流水线无已通过的可读资料。", 404)
            library = {"product": revision}
        if op == "product_list":
            return {
                "revision": library["product"],
                "files": [
                    dict(name=k, type=v["type"])
                    for k, v in benchmark.library(db, library)["files"].items()
                ],
            }
        if op in ("product_read", "product_asset"):
            require(
                a.path in benchmark.library(db, library)["files"], "当前资料不存在", 404
            )
            entry = benchmark.get_file(db, library, a.path)
            if op == "product_read":
                require(entry["type"] == "text", "图片请使用 product_asset")
                return {"text": entry["text"], "revision": library["product"]}
            require(entry["type"] == "image", "文字请使用 product_read")
            import base64

            return {
                "png": base64.b64encode(
                    (db.evidence / entry["folder"] / entry["file"]).read_bytes()
                ).decode(),
                "revision": library["product"],
            }
        if op == "feedback":
            require(g and a.note.strip(), msg("T115"))
            with db.conn() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM logs WHERE gid=? AND kind='feedback' AND ts>?",
                    (g["id"], now() - 1800000),
                ).fetchone()[0]
            require(count < 3, msg("T116"), 429)
            db.save(g, "feedback", message=a.note.strip())
            return {"ok": True, "remaining": 2 - count}
        if op in ("create", "add", "replace"):
            require(
                a.goal.strip() and a.history,
                msg("T117"),
            )
            require(
                Path(a.cwd).is_absolute()
                and Path(a.cwd).is_dir()
                and not a.cwd.startswith("\\\\"),
                msg("T118"),
            )
            old = None
            if op == "replace":
                require(g and not g["pause"] and a.note.strip(), msg("T127"))
                old = select(g, a.run)
                audit = self.archive_verdict(g, old, a)
                if not audit["passed"]:
                    db.save(
                        g,
                        "archive",
                        run=old["id"],
                        flow=old["name"],
                        message=audit["reason"],
                        note=a.note,
                        admin=False,
                        **audit,
                    )
                    return report(g, db) | dict(replaced=False, reason=audit["reason"])
            menu = {t["code"]: t for t in db.templates() if t["state"] == "enabled"}
            a.codes = [packages.canonical(k) for k in a.codes]
            require(
                len(set(a.codes)) == len(a.codes) and set(a.codes) <= menu.keys(),
                msg("T119"),
            )
            existing = [
                packages.canonical(x["code"])
                for x in (g or {}).get("runs", [])
                if x["state"] != "archived" and x is not old
            ]
            try:
                choice = benchmark.decide(db, user_text(a.history), a, menu, existing)
            except (checks.Unavailable, checks.Failure) as exc:
                raise HTTPException(503, str(exc)) from exc
            a.codes = [packages.canonical(k) for k in choice["codes"]]
            require(
                len(set(a.codes)) == len(a.codes)
                and set(a.codes) <= menu.keys()
                and not set(a.codes) & set(existing),
                msg("T120"),
            )
            choice.update(
                codes=sorted(a.codes),
                count=len(a.codes),
                selected=[
                    {"code": k, "name": menu[k]["name"]} for k in sorted(a.codes)
                ],
            )
            if not a.codes:
                if old:
                    return report(g, db) | dict(
                        replaced=False, reason="未选出替代流水线，原流水线已保留。"
                    )
                return report(g, db) | dict(decision=choice, needed=False)
            with packages.lock:
                latest = packages.definitions(db)
                require(
                    all(latest.get(k) == menu[k] for k in a.codes),
                    "S803 决策期间目录有变化，请重试。",
                )
                locked = {k: packages.pin(db, menu[k]) for k in a.codes}
            if old:
                old.update(state="archived", ended=now())
                if packages.canonical(old["code"]) == "0300":
                    for key in ("product", "changes"):
                        if key in g:
                            old[key] = g.pop(key)
            if not g:
                g = {
                    "sid": a.sid,
                    "title": a.title or a.history[-1].text[:60],
                    "runs": [],
                    "pause": "",
                    "created": now(),
                }
            if a.title:
                g["title"] = a.title
            before = current(g)
            for code in a.codes:
                source = a.history[-1].model_dump()
                p = dict(
                    locked[code],
                    id=len(g["runs"]) + 1,
                    state="open",
                    at=0,
                    created=now(),
                    passed=[],
                    origin=source,
                    history=[source],
                    goal=a.goal,
                    decision=choice,
                    root=str(Path(a.cwd).resolve()),
                    attempts=0,
                )
                renew(p)
                g["runs"].append(p)
            if before and current(g) != before:
                renew(before)
            db.save(
                g,
                "archive" if old else "create",
                **(
                    dict(
                        run=old["id"],
                        flow=old["name"],
                        note=a.note,
                        admin=False,
                        replacement=choice,
                        **audit,
                    )
                    if old
                    else {}
                ),
                message=msg(
                    "engine.259", flows="、".join(menu[x]["name"] for x in a.codes)
                ),
                goal=a.goal,
            )
            return report(g, self.store) | {
                "decision": choice,
                **({"replaced": True} if old else {}),
            }
        require(g and current(g), msg("T121"), 404)
        if a.title:
            g["title"] = a.title
        p = current(g)
        if op in ("rollback", "product_change"):
            require(
                not g["pause"] and a.ticket == p["ticket"] and a.note.strip(),
                "请提交有效 ticket 和理由，暂停期间不可操作。",
            )
            if op == "rollback":
                require(1 <= a.step <= p["at"], "只能退回当前节点之前的步骤。")
                if a.step == 1 and p["code"] in ("007", "0300"):
                    p.pop("source", None)
                p.update(
                    at=a.step - 1,
                    passed=p["passed"][: a.step - 1],
                    feedback="",
                    result=None,
                )
                renew(p)
                db.save(g, "rollback", run=p["id"], message=a.note, step=p["at"])
                return report(g, db)
            require(
                p["code"] in ("007", "0300")
                and p["at"] >= 1
                and g.get("product")
                and a.history,
                "当前无可变更的标杆资料。",
            )

            def assess():
                try:
                    return benchmark.change(db, g, p, a, user_text(a.history))
                except (checks.Failure, UnicodeError) as exc:
                    return {"passed": False, "reason": str(exc)}

            verdict = self.evaluate(g, p, assess)
            if verdict["passed"]:
                p.update(
                    at=2,
                    passed=p["passed"][:1]
                    + [dict(verdict, name=p["nodes"][1]["name"], check="study")],
                    feedback="",
                    result=None,
                )
                renew(p)
            db.save(g, "change", run=p["id"], message=verdict["reason"], **verdict)
            return report(g, db) | verdict
        if op == "sleep":
            require(
                not g["pause"] and a.seconds and a.note.strip(),
                msg("T122"),
            )
            if g.get("last_sleep"):
                denied = self.gate(
                    g,
                    p,
                    "重复休眠",
                    policy.resolve(policy.SLEEP),
                    user_text(a.history),
                    {
                        "上次休眠": g["last_sleep"],
                        "本次理由": a.note,
                        "秒数": a.seconds,
                    },
                )
                if denied:
                    return denied
            g["last_sleep"] = a.note
            g["sleep_until"] = now() + a.seconds * 1000
            db.save(g, "sleep", message=a.note, until=g["sleep_until"])
            return report(g, self.store)
        if op == "pause":
            require(
                a.note.strip() and not g["pause"],
                msg("T123"),
            )
            if not admin:
                require(a.history, msg("T124"))
                if policy.quiet(db.opt("settings")):
                    return self.audit(
                        g,
                        p,
                        msg("engine.302"),
                        [{"code": "T001", "reason": msg("T001")}],
                    )
                users = user_text(a.history)
                old = [
                    l["message"]
                    for l in reversed(db.logs(g["id"], "pause"))
                    if not l.get("admin") and l.get("run", 1) == p["id"]
                ]
                if old:
                    denied = self.gate(
                        g,
                        p,
                        "重复暂停",
                        policy.resolve(policy.REPEAT),
                        users,
                        {"历史已生效申请": old, "本次申请": a.note},
                    )
                    if denied:
                        return denied
                denied = self.gate(
                    g,
                    p,
                    "暂停审核",
                    policy.resolve(policy.PAUSE),
                    users,
                    {"本次申请": a.note},
                )
                if denied:
                    return denied
            g.pop("sleep_until", None)
            g["pause"] = a.note.strip()
            g["pause_seq"] = a.history[-1].seq if a.history else -1
            g["admin_pause"] = admin
            for run in live(g):
                renew(run)
            db.save(g, "pause", message=g["pause"], admin=admin, run=p["id"])
        elif op == "resume":
            require(g["pause"], msg("T125"))
            require(admin, msg("T126"), 403)
            g["pause"] = ""
            db.save(g, "resume", message=msg("engine.338"), admin=admin)
        elif op == "archive":
            p = select(g, a.run)
            require(a.note.strip(), msg("T127"))
            if admin:
                result = {"passed": True, "reason": msg("engine.343")}
            else:
                result = self.archive_verdict(g, p, a)
            if result["passed"]:
                p.update(state="archived", ended=now())
                if packages.canonical(p["code"]) == "0300":
                    for key in ("product", "changes"):
                        if key in g:
                            p[key] = g.pop(key)
                if not current(g):
                    g["pause"] = ""
            db.save(
                g,
                "archive",
                run=p["id"],
                flow=p["name"],
                message=result["reason"],
                note=a.note,
                admin=admin,
                history=p["history"] if not admin else [],
                attempt=p["attempts"],
                **result,
            )
            return report(g, self.store) | {
                "archived": result["passed"],
                "reason": result["reason"],
                "ask_user": result.get("need_user_confirmation", False),
                "remaining": 3 - p["attempts"],
            }
        elif op in ("restart", "submit"):
            require(not g["pause"], msg("T130"))
            g.pop("sleep_until", None)
            require(p["ticket"] == a.ticket, msg("T131"))
            if op == "restart":
                require(a.note.strip(), msg("T132"))
                p.pop("source", None)
                p.update(at=0, passed=[], feedback="", result=None)
                p.pop("prototype_plan", None)
                renew(p)
                db.save(g, "restart", run=p["id"], flow=p["name"], message=a.note)
            else:
                return self.submit(g, p, a)
        else:
            raise HTTPException(404, msg("T134"))
        return report(g, self.store)

    def archive_verdict(self, g, p, a):
        messages = evidence(p, a.history)
        require(len(messages) > 1, msg("T128"))
        if p.get("round") != messages[-1]["id"]:
            p.update(round=messages[-1]["id"], attempts=0)
        require(
            p["attempts"] < 3,
            msg("T129"),
        )
        record = {
            "流水线": p["name"],
            "任务目标": p["goal"],
            "用户发言": user_text(a.history),
            "申请理由": a.note,
        }
        result = self.evaluate(
            g,
            p,
            lambda: checks.judge(
                self.store.opt("settings"), msg(checks.ARCHIVE), record
            ),
        )
        p["attempts"] += 1
        return result

    def evaluate(self, g, p, fn):
        self.checking[g["sid"]] = p["id"]
        try:
            return fn()
        except Exception as e:
            message = (
                str(e)
                if isinstance(e, checks.Unavailable)
                else msg("S104", error=type(e).__name__)
            )
            trace = uuid4().hex[:12]
            message = f"S804 {p['code']}.{p['at'] + 1:02} @{p.get('version', 'legacy')[:12]} {p['nodes'][p['at']]['name'] if p['at'] < len(p['nodes']) else '归档'} 执行异常 {message} 追踪号 {trace}"
            self.store.save(
                g,
                "error",
                message=message,
                run=p["id"],
                flow=p["name"],
                step=p["at"],
                trace=trace,
            )
            raise HTTPException(503, msg("engine.417", message=message)) from e
        finally:
            self.checking.pop(g["sid"], None)

    def submit(self, g, p, a):
        db = self.store
        index = p["at"]
        n = p["nodes"][index]
        history = [m.model_dump() for m in recent(a.history)]
        require(history, msg("T133"))
        folder = db.evidence / uuid4().hex
        folder.mkdir()
        start = now()

        def run():
            if "version" not in p:
                # Pre-package tasks keep their stored definitions and builtin dispatch.
                import hashlib

                scripts = [
                    "def verify(ctx):\n    return ctx.builtin("
                    + repr(node["check"])
                    + ")\n"
                    for node in p["nodes"]
                ]
                digest = hashlib.sha256(
                    json.dumps([p["nodes"], scripts], sort_keys=True).encode()
                ).hexdigest()
                with db.conn() as connection:
                    connection.execute(
                        "INSERT OR IGNORE INTO options VALUES(?,?)",
                        ("scripts." + digest, json.dumps(scripts)),
                    )
                p.update(version=digest, review_text={})
                if packages.canonical(p["code"]) == "0300":
                    p["scoring"] = {
                        k: benchmark.config(db, k) for k in benchmark.DEFAULTS
                    }
            ctx = Stage(db, g, p, a, folder, history)
            sample = (
                db.path
                / "node-samples"
                / packages.canonical(p["code"])
                / f"{index + 1:02}"
                / folder.name
            )
            ctx.capture(sample)
            ctx.root = (sample / "input").resolve()
            ctx.private = sample / "private"
            try:
                result = ctx.execute()
            except Exception as exc:
                (sample / "output.json").write_text(
                    json.dumps(
                        dict(system_error=type(exc).__name__, stage=n["name"]),
                        ensure_ascii=False,
                    ),
                    "utf8",
                )
                raise
            (sample / "output.json").write_text(
                json.dumps(result, ensure_ascii=False), "utf8"
            )
            return result

        try:
            result = self.evaluate(g, p, run)
        finally:
            # APK nodes are checked against the recorded SHA-256, never re-delivered from storage.
            (folder / "artifact.apk").unlink(missing_ok=True)
            if n["check"] == "stage":
                for tmp in folder.glob("artifact.*"):
                    tmp.unlink(missing_ok=True)
            if n["check"] == "plan":
                (folder / "artifact.md").unlink(missing_ok=True)
        result.update(folder=folder.name, name=n["name"], check=n["check"])
        renew(p)
        p.update(result="PASS" if result["passed"] else "FAIL", feedback="")
        if result["passed"]:
            g.pop("last_sleep", None)
            if p["code"] in ("003", "0100") and n["check"] == "plan":
                p["prototype_plan"] = a.path
            elif result.get("plan_path"):
                p["prototype_plan"] = result["plan_path"]
            p["passed"].append(result)
            p["at"] += 1
            if p["at"] == len(p["nodes"]):
                p.update(state="done", ended=now())
        else:
            destination = result.get("return_to", n["rollback"])
            if not isinstance(destination, int) or not 1 <= destination <= index + 1:
                destination = index + 1
            p["at"] = destination - 1
            p["passed"] = p["passed"][: p["at"]]
            p["feedback"] = result["reason"]
            if p["at"] == 0:
                p.pop("source", None)
                p.pop("prototype_plan", None)
        db.save(
            g,
            "verify",
            run=p["id"],
            flow=p["name"],
            step=index,
            elapsed=now() - start,
            version=p.get("version", "legacy"),
            message=result["reason"],
            rollback=None if result["passed"] else p["at"],
            **result,
        )
        return report(g, self.store) | {
            "verdict": p["result"],
            "reason": result["reason"],
            "submitted": n["name"],
            "phase": result.get("phase", "ai"),
            "action": "advance"
            if result["passed"]
            else ("retry" if p["at"] == index else "rollback"),
            "scores": result.get("scores", []),
            "violations": result.get("violations", []),
            "resources": result.get("resources", {}),
            "materials_rejected": result.get("materials_rejected", []),
            "submitted_stage": f"{p['code']}.{index + 1:02}",
        }
