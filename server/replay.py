"""Maintenance-only replay. Execute trusted installed or previously pinned scripts."""

import argparse
import json
import os
import re
import shutil
from types import SimpleNamespace
from uuid import uuid4

from . import packages
from .engine import RequestData
from .stages import Stage
from .store import Store


def replay(db, code, step, sample, latest=False):
    if (
        not re.fullmatch(r"[0-9]{4}", code)
        or not re.fullmatch(r"[a-f0-9]{32}", sample)
        or not 1 <= step <= 40
    ):
        raise ValueError("无效样本编号")
    folder = db.path / "node-samples" / code / f"{step:02}" / sample
    record = json.loads((folder / "input.json").read_text("utf8"))
    run = record["run"]
    if (
        packages.canonical(run["code"]) != code
        or run["at"] != step - 1
        or step > len(run["nodes"])
    ):
        raise ValueError("节点与样本不匹配")
    work = db.path / "node-tests" / code / f"{step:02}" / uuid4().hex
    work.mkdir(parents=True)
    if latest:
        current = packages.definitions(db)[code]
        if (
            step > len(current["nodes"])
            or current["nodes"][step - 1]["check"] != run["nodes"][step - 1]["check"]
        ):
            raise ValueError("新版节点不兼容")
        sources = packages.scripts(current)
        run.pop("review_text", None)
        if code == "0300":
            from . import benchmark

            run["scoring"] = {k: benchmark.config(db, k) for k in benchmark.DEFAULTS}
        run["nodes"] = current["nodes"]
    else:
        sources = record.get("scripts") or db.opt("scripts." + run["version"])

    def opt(key):
        if key == "settings":
            return db.opt(key)
        if key == "scripts." + run["version"]:
            return sources
        raise KeyError(key)

    # Do not provide a database handle, task manager or prior verdicts to test runs.
    evidence = work / "evidence"
    if (folder / "evidence").exists():
        shutil.copytree(folder / "evidence", evidence)
    output = evidence / uuid4().hex
    output.mkdir(parents=True)
    shutil.copytree(folder / "input", work / "input")
    isolated = SimpleNamespace(path=work / "private", opt=opt, evidence=evidence)
    run["root"] = str(work / "input")
    ctx = Stage(
        isolated,
        record.get("group", {}),
        run,
        RequestData(sid="replay", **record["args"]),
        output,
        record["history"],
    )
    ctx.private = isolated.path
    result = ctx.execute()
    (work / "output.json").write_text(json.dumps(result, ensure_ascii=False), "utf8")
    return work


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("code")
    parser.add_argument("step", type=int)
    parser.add_argument("sample")
    parser.add_argument("--latest", action="store_true")
    args = parser.parse_args()
    db = Store(os.environ.get("VERIFIER_DATA") or packages.ROOT / "data")
    print(replay(db, args.code, args.step, args.sample, args.latest))
