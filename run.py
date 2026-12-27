"""Local entry point. Keep generated secrets and application state out of Git."""

import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

from server.store import Store, encode

base = Path(__file__).resolve().parent


def start():
    mode = sys.argv[1] if len(sys.argv) > 1 else "open"
    data = Path(os.environ.get("VERIFIER_DATA", base / "data"))
    path = data / "temp"
    path.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(path)
    port = int(os.environ.get("VERIFIER_PORT", "27410"))
    db = Store(data)
    url = f"http://127.0.0.1:{port}"
    if mode == "init":
        (data / "plugin.json").write_text(
            encode({"key": db.opt("plugin"), "port": port, "autostart": True}),
            encoding="utf8",
        )
        return
    if mode == "serve":
        uvicorn.run(
            "server.main:create_app",
            factory=True,
            host="127.0.0.1",
            port=port,
            access_log=False,
        )
        return
    with httpx.Client(trust_env=False, timeout=4) as client:
        for i in range(35):
            try:
                resp = client.get(url + "/health")
                if resp.json().get("service") != "DSH Verifier":
                    raise SystemExit("Port already in use")
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not i:
                    with (data / "service.log").open("ab") as log:
                        subprocess.Popen(
                            [sys.executable, str(base / "run.py"), "serve"],
                            cwd=base,
                            stdout=log,
                            stderr=log,
                            stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                time.sleep(0.4)
        else:
            raise SystemExit("Service unavailable. See data/service.log")
    if mode in {"open", "prompts"}:
        webbrowser.open(
            url
            + "/#access="
            + db.opt("admin")
            + ("/prompts" if mode == "prompts" else "")
        )
    print(url)


if __name__ == "__main__":
    start()
