"""Bounded interaction scripts. Only the administrator can configure raw gestures."""

import re
import xml.etree.ElementTree as ET

from .catalog import MAX_DOCUMENT
from .messages import msg


class Failure(Exception):
    """A reproducible defect."""


class Unavailable(Exception):
    """Infrastructure error. Do not issue a verdict."""


def plan(document):
    if len(document) > MAX_DOCUMENT:
        raise Failure(
            msg("journey.19", length=len(document), MAX_DOCUMENT=MAX_DOCUMENT)
        )
    blocks = re.findall(r"(?ms)^```journey[ \t]*\n(.*?)^```[ \t]*$", document)
    if len(blocks) > 1 or len(
        re.findall(r"(?mi)^[ \t]*```\s*journey", document)
    ) != len(blocks):
        raise Failure(msg("journey.24"))
    steps = []
    if blocks:
        steps = [line.strip() for line in blocks[0].splitlines() if line.strip()]
        if (
            not 1 <= len(steps) <= 8
            or not steps[-1].startswith("expect ")
            or not all(
                re.fullmatch(r"(click|expect) \S[^\r\n]{0,99}", s) for s in steps
            )
        ):
            raise Failure(msg("journey.36"))
    clean = re.sub(r"(?ms)^```.*?^```[ \t]*$", "", document)
    parts = re.split(r"(?m)^##[ \t]+([^\n]+?)[ \t]*$", clean)
    for title in ("目标", "操作步骤", "预期结果"):
        contents = [s.strip() for t, s in zip(parts[1::2], parts[2::2]) if t == title]
        if len(contents) != 1:
            raise Failure(msg("journey.43", title=title))
        body = contents[0]
        if title == "操作步骤" and steps and not body:
            continue
        if not re.search(r"\w", body) or re.fullmatch(
            r"(?i)[\W_]*(todo|tbd|待定|待补充|略|无)[\W_]*", body
        ):
            raise Failure(msg("journey.50", title=title))
    return steps


def target(xml, package, label, click):
    """Match a visible, unambiguous node inside the foreground application only."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise Unavailable(msg("journey.59")) from exc
    matches = set()

    def visit(node, enabled=True):
        if node.get("visible-to-user") == "false":
            return
        enabled = enabled and node.get("enabled") != "false"
        if node.get("package") == package and (enabled or not click):
            values = {
                node.get(k, "").strip() for k in ("text", "content-desc", "resource-id")
            }
            bounds = re.fullmatch(
                r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", "")
            )
            if label in values and bounds:
                x, y, right, bottom = map(int, bounds.groups())
                if right > x and bottom > y:
                    matches.add(((x + right) // 2, (y + bottom) // 2))
        for child in node:
            visit(child, enabled)

    visit(root)
    if click and len(matches) > 1:
        raise Failure(msg("journey.82"))
    return next(iter(matches), None)
