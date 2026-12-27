"""Optional Git sync status check. Disabled unless environment variables are set."""

import os
import subprocess
import threading
from contextlib import asynccontextmanager

from .packages import ROOT

REF = "refs/verifier/sync"


def git(*args):
    return (
        subprocess.run(
            ["git", "-C", str(ROOT), *args],
            check=True,
            timeout=35,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GCM_INTERACTIVE": "Never",
                "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8",
            },
        )
        .stdout.decode("utf8")
        .strip()
    )


def check():
    remote = os.environ.get("VERIFIER_GIT_REMOTE", "").strip()
    project = os.environ.get("VERIFIER_GIT_PROJECT", "").strip()
    branch = os.environ.get("VERIFIER_GIT_BRANCH", "main").strip() or "main"
    if not remote or not project:
        return "未启用 Git 检查"
    try:
        if git("remote", "get-url", "origin") != remote:
            return "未绑定指定 Git 仓库"
        git(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            "origin",
            f"refs/heads/{branch}:" + REF,
        )
        tree = git("rev-parse", "--verify", REF + ":" + project)
        dirty = git("status", "--porcelain", "--", project)
        if dirty:
            return "本机流水线有未同步修改"
        if tree != git("rev-parse", "--verify", "HEAD:" + project):
            return "远端流水线有更新，待同步 · " + tree[:10]
        return "已与远端 Git 一致 · " + tree[:10]
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return "Git 检查未完成，使用本机版本"


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            app.state.git_status = check()
            stop.wait(900)

    if app.state.engine.store.path == (ROOT / "data").resolve():
        threading.Thread(target=poll, daemon=True, name="verifier-git-check").start()
    try:
        yield
    finally:
        stop.set()
