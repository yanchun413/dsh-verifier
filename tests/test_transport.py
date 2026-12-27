"""Run the real plugin over loopback, substituting only the DSH session and clock."""

import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import uvicorn

from server.main import create_app


def test_roundtrip(tmp_path, monkeypatch):
    from server import policy,benchmark
    monkeypatch.setattr(benchmark,"decide",lambda db,u,a,*rest:dict(codes=a.codes,category="APP"))

    monkeypatch.setattr(policy, "quiet", lambda cfg: False)
    monkeypatch.setattr(policy, "screen", lambda *args: [])
    app = create_app(tmp_path / "data")
    store = app.state.engine.store
    dest = tmp_path / "plugin"
    dest.mkdir()
    for file in ("index.js", "package.json","prompts.json"):
        shutil.copyfile(Path(__file__).parents[1] / "plugin" / file, dest / file)
    with store.conn() as c:
        node = {
            "name": "proof",
            "task": "write report",
            "rule": "private",
            "pattern": "ready",
            "check": "file",
            "rollback": 1,
        }
        c.execute(
            "INSERT INTO templates VALUES(?,?)",
            (
                "099",
                json.dumps(
                    {
                        "name": "Acceptance",
                        "code": "099",
                        "priority": 70,
                        "nodes": [node],
                    }
                ),
            ),
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        (store.path / "plugin.json").write_text(
            json.dumps({"port": port, "key": store.opt("plugin")})
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        th = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        th.start()
        try:
            for _ in range(600):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            subprocess.run(
                ["node", str(Path(__file__).with_name("transport.mjs"))],
                cwd=tmp_path,
                timeout=60,
                check=True,
            )
            assert len(store.logs(kind="wake")) == 1
            assert store.groups()[0]["status"] == "completed"
        finally:
            server.should_exit = True
            th.join(timeout=5)
