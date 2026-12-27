import os
import re
import secrets
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import git_check, packages, prompt_editor
from .catalog import Template
from .engine import Engine, RequestData, require
from .messages import active, msg, read_overrides
from .store import Store, current, encode, now, order, status

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    endpoint: str = ""
    model: str = ""
    key: str = ""
    serial: str = Field(default="", pattern=r"^(emulator-\d+)?$")
    quiet_start: str = Field(default="23:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_end: str = Field(default="08:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    context: int = Field(default=1048576, ge=16384, le=4000000)
    idle: int = Field(default=120, ge=120, le=86400)


class Pulse(BaseModel):
    sid: str
    epoch: str
    idle_ms: int = Field(ge=0)
    running: bool
    queued: int = Field(ge=0)


class Receipt(BaseModel):
    sid: str
    rpc: str
    sent: bool
    detail: str = ""


class Operation(BaseModel):
    note: str = Field(default="", max_length=4000)
    run: int = 0


def create_app(directory=None):
    db = Store(directory or os.environ.get("VERIFIER_DATA") or ROOT / "data")
    engine = Engine(db)
    app = FastAPI(
        lifespan=git_check.lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.engine = engine
    app.state.git_status = "等待 Git 检查"
    app.state.seen = 0
    app.state.plugin_version = None
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    def auth(role):
        def check(authorization: str = Header(default="")):
            require(
                secrets.compare_digest(
                    authorization.encode(), ("Bearer " + db.opt(role)).encode()
                ),
                msg("main.69"),
                401,
            )

        return [Depends(check)]

    admin, plugin = auth("admin"), auth("plugin")

    from .benchmark import mount

    mount(app, db, admin)
    prompt_editor.mount(app, db, admin)
    from . import maintenance
    maintenance.mount(app,admin)

    @app.middleware("http")
    async def guard(req: Request, call_next):
        token = active.set(read_overrides(db.path))
        try:
            if req.headers.get("origin") not in (
                None,
                "http://" + req.headers.get("host", ""),
            ):
                return JSONResponse({"detail": msg("main.83")}, 403)
            response = await call_next(req)
        finally:
            active.reset(token)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(req, exc):
        return JSONResponse(
            {
                "detail": msg(
                    "T101",
                    field=".".join(map(str, exc.errors()[0]["loc"])),
                    detail=str(exc.errors()[0]["msg"])[:180],
                )
            },
            422,
        )

    @app.get("/health")
    def health():
        return {
            "service": "DSH Verifier",
            "version": "0.7.1",
            "plugin_version": app.state.plugin_version,
            "connected": now() - app.state.seen < 30000,
        }

    @app.get("/plugin/menu", dependencies=plugin)
    def menu():
        return [
            {k: t[k] for k in ("code", "name", "scope")}
            for t in db.templates()
            if t["state"] == "enabled"
        ]

    @app.post("/plugin/task/{op}", dependencies=plugin)
    def task(op: str, a: RequestData):
        return engine.action(op, a)

    @app.get("/plugin/watch", dependencies=plugin)
    def watch(replies: bool = False, version: str = ""):
        app.state.seen = now()
        app.state.plugin_version = version[:30] or ("0.3.0" if replies else "legacy")
        with db.conn() as c:
            paused = (
                [
                    {"sid": sid, "pausedAt": seq}
                    for sid, seq in c.execute(
                        "SELECT sid,json_extract(body,'$.pause_seq') FROM groups WHERE state='paused' AND json_extract(body,'$.admin_pause')=0"
                    )
                ]
                if replies
                else []
            )
            return paused + [
                {"sid": r[0], "due": True} if r[1] else r[0]
                for r in c.execute(
                    "SELECT sid,json_extract(body,'$.sleep_until') FROM groups WHERE state='active'"
                )
                if r[0] not in engine.checking and (not r[1] or r[1] <= now())
            ]

    @app.post("/plugin/pulse", dependencies=plugin)
    def pulse(q: Pulse):
        if q.running or q.queued or not q.epoch:
            return {}
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            g = db.group(q.sid)
            if not g or status(g) != "active" or q.sid in engine.checking:
                return {}
            deadline = g.get("sleep_until")
            if deadline and deadline > now():
                return {}
            if not deadline and q.idle_ms < db.opt("settings")["idle"] * 1000:
                return {}
            old = c.execute(
                "SELECT epoch,at,sent FROM wakes WHERE sid=?", (q.sid,)
            ).fetchone()
            if old and old[0] == q.epoch and (old[2] or now() - old[1] < 120000):
                return {}
            rpc = str(uuid.uuid4())
            c.execute(
                "INSERT OR REPLACE INTO wakes VALUES(?,?,?,?,0)",
                (q.sid, q.epoch, rpc, now()),
            )
            p = current(g)
            text = msg("dsh.wake", flow=p["name"], node=p["nodes"][p["at"]]["name"])
            return {"rpc": rpc, "text": text}

    @app.post("/plugin/receipt", dependencies=plugin)
    def receipt(q: Receipt):
        with db.conn() as c:
            r = c.execute(
                "UPDATE wakes SET sent=? WHERE sid=? AND rpc=? AND sent=0",
                (1 if q.sent else -1, q.sid, q.rpc),
            )
            if r.rowcount:
                c.execute(
                    "INSERT INTO logs(gid,kind,ts,body) SELECT id,'wake',?,? FROM groups WHERE sid=?",
                    (
                        now(),
                        encode(
                            {
                                "sent": q.sent,
                                "message": msg("main.190")
                                if q.sent
                                else msg("main.192", detail=q.detail[:120]),
                                "rpc": q.rpc,
                            }
                        ),
                        q.sid,
                    ),
                )
                if q.sent:
                    c.execute(
                        "UPDATE groups SET body=json_remove(body,'$.sleep_until') WHERE sid=?",
                        (q.sid,),
                    )
                if not q.sent:
                    c.execute("DELETE FROM wakes WHERE sid=?", (q.sid,))
        return {"ok": True}

    @app.get("/admin/groups", dependencies=admin)
    def groups():
        rows = db.groups()
        for g in rows:
            if g["sid"] in engine.checking:
                g["status"] = "checking"
        return dict(
            groups=rows,
            git_status=app.state.git_status,
            package_errors=getattr(db, "package_errors", {}),
            **health(),
        )

    @app.get("/admin/groups/{gid}", dependencies=admin)
    def group(gid: int):
        g = db.group(gid)
        require(g, msg("main.219"), 404)
        p = current(g)
        for run in g["runs"]:
            run["priority"] = order(run)
        return dict(
            **g,
            logs=db.logs(gid),
            status="checking" if g["sid"] in engine.checking else status(g),
            current=p["id"] if p else None,
        )

    @app.post("/admin/groups/{gid}/{op}", dependencies=admin)
    def operate(gid: int, op: str, a: Operation):
        g = db.group(gid)
        require(g and op in ["archive", "pause", "resume"], msg("main.231"), 404)
        return engine.action(
            op, RequestData(sid=g["sid"], **a.model_dump()), admin=True
        )

    @app.get("/admin/events", dependencies=admin)
    def events(kind: str | None = None):
        return db.logs(kind=kind)

    @app.get("/admin/templates", dependencies=admin)
    def templates():
        return db.templates()

    @app.put("/admin/templates", dependencies=admin)
    def put(t: Template):
        try:
            with packages.lock, db.conn() as c:
                return packages.save_template(db, c, t)
        except (ValueError, SyntaxError):
            from fastapi import HTTPException

            raise HTTPException(
                422, "C003 模板与节点脚本不兼容，请检查编号、类型及规则。"
            )

    @app.get("/admin/settings", dependencies=admin)
    def settings():
        v = {"quiet_start": "23:00", "quiet_end": "08:00", **db.opt("settings")}
        v["has_key"] = bool(v.pop("key"))
        return v

    @app.put("/admin/settings", dependencies=admin)
    def update(s: Settings):
        if s.endpoint:
            u = urlsplit(s.endpoint)
            require(
                u.hostname
                and not u.username
                and not u.password
                and not u.query
                and not u.fragment
                and (
                    u.scheme == "https"
                    or (
                        u.scheme == "http"
                        and u.hostname in ["localhost", "127.0.0.1", "::1"]
                    )
                ),
                msg("main.276"),
                422,
            )
        old = db.opt("settings")
        if not s.key and old["endpoint"] == s.endpoint:
            s.key = old["key"]
        with db.conn() as c:
            c.execute(
                "UPDATE options SET body=? WHERE key='settings'", (s.model_dump_json(),)
            )
        return settings()

    @app.get("/admin/images/{folder}/{file}", dependencies=admin)
    def screen(folder: str, file: str):
        require(
            re.fullmatch("[a-f0-9]{32}", folder)
            and re.fullmatch(r"screen-\d+\.png", file),
            msg("main.293"),
            404,
        )
        path = db.evidence / folder / file
        require(path.is_file(), msg("main.293"), 404)
        return FileResponse(path, media_type="image/png")

    @app.get("/admin/images/{folder}", dependencies=admin)
    def screenshots(folder: str):
        require(re.fullmatch("[a-f0-9]{32}", folder), msg("main.302"), 404)
        return sorted(
            (
                p.name
                for p in (db.evidence / folder).glob("screen-*.png")
                if re.fullmatch(r"screen-\d+\.png", p.name)
            ),
            key=lambda s: int(s[7:-4]),
        )

    # No credentials for the loopback reader. Mutations stay on the authenticated routes.
    @app.get("/view/groups")
    def view_groups():
        return groups()

    @app.get("/view/groups/{gid}")
    def view_group(gid: int):
        v = group(gid)
        for run in v["runs"]:
            for field in ("ticket", "history", "origin", "root"):
                run.pop(field, None)
        return v

    app.get("/view/events")(events)
    app.get("/view/templates")(templates)
    app.get("/view/settings")(settings)
    app.get("/view/images/{folder}/{file}")(screen)
    app.get("/view/images/{folder}")(screenshots)

    app.mount("/", StaticFiles(directory=ROOT / "web", html=True))
    return app
