import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .catalog import Template, default_templates


def encode(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def now():
    return int(time.time() * 1000)


def order(p):
    from .packages import canonical

    return int(canonical(p["code"])) if p.get("code") else p["priority"]


def live(g):
    return sorted(
        [p for p in g["runs"] if p["state"] == "open"],
        key=lambda p: (order(p), p["id"]),
    )


def current(g):
    return next(iter(live(g)), None)


def status(g):
    return "completed" if not current(g) else ("paused" if g["pause"] else "active")


def summary(g):
    p = current(g)
    return {
        "sid": g["sid"],
        "id": g["id"],
        "title": g["title"],
        "status": status(g),
        "updated": g["updated"],
        "created": g["created"],
        "pause": g["pause"],
        "sleep_until": g.get("sleep_until", 0),
        "count": len(live(g)),
        "flow": p["name"] if p else "",
        "step": p["at"] + 1 if p else 0,
        "node": p["nodes"][p["at"]]["name"] if p else "",
        "total": len(p["nodes"]) if p else 0,
        "result": p.get("result") if p else "",
        "last": g.get("last", ""),
    }


# Fingerprints of the shipped 0.2 templates. Respect local customizations.
LEGACY = {
    "003": "ce3548e52466e51abd3f",
    "001": "8078b1988147a83a4055",
    "002": "8fa28def6f24c59607ef",
    "004": "979051e2abe1e2fc9377",
    "005": "bbb972e0c6bd2a9af499",
}


PREVIOUS = {
    "003": "0ee1c72f9671af2996dc",
    "001": "849090e81e202696ec63",
    "002": "340b9b58e42e6d10e5d8",
    "004": "0c145e64b5c521a4b2bc",
    "005": "95ffeb34cd54dce011ed",
}


def is_legacy(t):
    return hashlib.sha256(json.dumps(t, sort_keys=True).encode()).hexdigest()[:20] in (
        LEGACY.get(t["code"]),
        PREVIOUS.get(t["code"]),
    )


def upgrade(c):
    if c.execute("SELECT 1 FROM options WHERE key='upgrade04'").fetchone():
        return
    defaults = {v["code"]: Template(**v).model_dump() for v in default_templates()}
    for code, body in c.execute("SELECT code,body FROM templates").fetchall():
        if code in defaults and is_legacy(json.loads(body)):
            c.execute(
                "UPDATE templates SET body=? WHERE code=?",
                (encode(defaults[code]), code),
            )
    for gid, body in c.execute(
        "SELECT id,body FROM groups WHERE state IN ('active','paused')"
    ).fetchall():
        group = json.loads(body)
        for run in live(group):
            if run["code"] in defaults and is_legacy(
                {k: run[k] for k in ("code", "priority", "name", "nodes")}
            ):
                run["nodes"] = defaults[run["code"]]["nodes"]
                run["ticket"] = secrets.token_hex(16)
                run["feedback"] = ""
        c.execute("UPDATE groups SET body=? WHERE id=?", (encode(group), gid))
    c.execute("INSERT INTO options VALUES('upgrade04','true')")


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(exist_ok=True, parents=True)
        self.evidence = self.path / "evidence"
        self.evidence.mkdir(exist_ok=True)
        self.db = self.path / "verifier.sqlite3"
        with self.conn() as c:
            c.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY, sid TEXT UNIQUE, state TEXT, body TEXT);
            CREATE TABLE IF NOT EXISTS templates(code TEXT PRIMARY KEY,body TEXT);
            CREATE TABLE IF NOT EXISTS options(key TEXT PRIMARY KEY,body TEXT);
            CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY,gid INTEGER,kind TEXT,ts INTEGER,body TEXT);
            CREATE INDEX IF NOT EXISTS log_by_group ON logs(gid,id);
            CREATE TABLE IF NOT EXISTS wakes(sid TEXT PRIMARY KEY,epoch TEXT,rpc TEXT,at INTEGER,sent INTEGER);""")
            for t in default_templates():
                c.execute(
                    "INSERT OR IGNORE INTO templates VALUES(?,?)",
                    (t["code"], Template(**t).model_dump_json()),
                )
            upgrade(c)
            for key in ["admin", "plugin"]:
                c.execute(
                    "INSERT OR IGNORE INTO options VALUES(?,?)",
                    (key, encode(secrets.token_urlsafe(36))),
                )
            c.execute(
                "INSERT OR IGNORE INTO options VALUES(?,?)",
                (
                    "settings",
                    encode(
                        {
                            "endpoint": "",
                            "model": "",
                            "key": "",
                            "serial": "",
                            "idle": 120,
                        }
                    ),
                ),
            )

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.db, timeout=10)
        try:
            with c:
                yield c
        finally:
            c.close()

    def opt(self, k):
        with self.conn() as c:
            return json.loads(
                c.execute("SELECT body FROM options WHERE key=?", (k,)).fetchone()[0]
            )

    def templates(self):
        from .packages import definitions

        return list(definitions(self).values())

    def group(self, key):
        field = "id" if isinstance(key, int) else "sid"
        with self.conn() as c:
            row = c.execute(
                f"SELECT body FROM groups WHERE {field}=?", (key,)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def groups(self):
        with self.conn() as c:
            return sorted(
                [
                    summary(json.loads(row[0]))
                    for row in c.execute("SELECT body FROM groups")
                ],
                key=lambda x: -x["updated"],
            )

    def logs(self, gid=None, kind=None):
        sql = "SELECT id,gid,kind,ts,body FROM logs WHERE (? IS NULL OR gid=?) AND (? IS NULL OR kind=?) ORDER BY id DESC"
        if not gid:
            sql += " LIMIT 500"
        with self.conn() as c:
            return [
                dict(log_id=i, gid=g, kind=k, time=t, **json.loads(b))
                for i, g, k, t, b in c.execute(sql, (gid, gid, kind, kind))
            ]

    def save(self, g, kind, **event):
        g["updated"] = now()
        g["last"] = event.get("message", "")
        with self.conn() as c:
            if "id" not in g:
                g["id"] = c.execute(
                    "INSERT INTO groups(sid) VALUES(?)", (g["sid"],)
                ).lastrowid
            c.execute(
                "UPDATE groups SET state=?,body=? WHERE id=?",
                (status(g), encode(g), g["id"]),
            )
            c.execute(
                "INSERT INTO logs(gid,kind,ts,body) VALUES(?,?,?,?)",
                (g["id"], kind, now(), encode(event)),
            )
            if status(g) != "active" or kind == "sleep":
                c.execute("DELETE FROM wakes WHERE sid=?", (g["sid"],))
