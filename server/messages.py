"""Shared Verifier copy. Bind one immutable set of overrides per HTTP request."""

import json
import re
from contextvars import ContextVar
from pathlib import Path

DEFAULTS = json.loads(
    (Path(__file__).resolve().parents[1] / "plugin/prompts.json").read_text("utf8")
)
active = ContextVar("verifier_texts", default=None)
VARIABLE = re.compile(r"\{(\w+)\}")


def msg(key, **params):
    text = (active.get() or {}).get(key, DEFAULTS[key]["default"])
    if not params:
        return text
    return VARIABLE.sub(lambda m: str(params[m[1]]), text)


def read_overrides(path):
    try:
        return json.loads((path / "prompts.json").read_text("utf8"))
    except FileNotFoundError:
        return {}
