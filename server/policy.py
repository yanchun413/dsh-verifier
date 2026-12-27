"""Independent gates. Only the service resolves rule IDs and attached resources."""

from datetime import datetime

from . import checks
from .messages import msg

REPEAT = {"R001": msg("R001")}
PAUSE = {
    "P001": msg("P001"),
    "P001-01": msg("P001-01"),
    "P002": msg("P002"),
    "P003": msg("P003"),
    "P004": msg("P004"),
}
SLEEP = {
    "H002": msg("H002"),
    "H003": msg("H003"),
}


def resolve(group):
    return {code: msg(code) for code in group}


def quiet(cfg, moment=None):
    clock = (moment or datetime.now()).strftime("%H:%M")
    start, end = cfg.get("quiet_start", "23:00"), cfg.get("quiet_end", "08:00")
    return start <= clock < end if start <= end else clock >= start or clock < end


def screen(cfg, rules, users, request):
    return checks.judge(
        cfg,
        msg("ai.gate"),
        {"用户描述": users, "DSH申请及举证": request},
        rules=rules,
    )


def decision(hits):
    return {
        "passed": not hits,
        "violations": hits,
        "reason": "；".join(x["code"] + " " + x["reason"] for x in hits)
        or msg("gate.pass"),
        "resources": {
            x["code"]: msg("resources.P001-01").splitlines()
            if x["code"] == "P001-01"
            else []
            for x in hits
        },
    }
