"""Independent checks. Never execute commands supplied by the agent."""

import base64
import hashlib
import io
import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
from PIL import Image, ImageStat
from pydantic import BaseModel, ConfigDict, Field

from .catalog import IMAGE_EXT, MAX_IMAGES, MAX_PIXELS, MAX_TEXT, TEXT_EXT
from .journey import Failure, Unavailable, plan
from .messages import msg
from .store import encode


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    passed: bool
    reason: str = Field(min_length=1, max_length=1500)
    need_user_confirmation: bool = False


ARCHIVE = "ai.archive"
JUDGE = "ai.judge"


class Hit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str
    reason: str = Field(min_length=1, max_length=700)


class Matches(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    violations: list[Hit]


def system_text(rule, rules=None):
    prompt = msg(JUDGE)
    if rules:
        prompt = msg("ai.match") + encode(rules)
    return prompt + "\n" + rule


def judge(cfg, rule, material, images=(), *, rules=None, schema=None):
    if not cfg["endpoint"] or not cfg["model"]:
        raise Unavailable(msg("S100"))
    blocks = [{"type": "text", "text": encode(material)}]
    budget = 24_000_000
    for i, path in enumerate(images, 1):
        with Image.open(path) as im:
            im.thumbnail((1200, 1800))
            rgb = im.convert("RGB")
            for quality in (88, 76, 64, 52, 40):
                out = io.BytesIO()
                rgb.save(out, "JPEG", quality=quality)
                url = (
                    "data:image/jpeg;base64,"
                    + base64.b64encode(out.getvalue()).decode()
                )
                if len(url) <= budget // (len(images) - i + 1):
                    break
            budget -= len(url)
            if budget < 0:
                raise Failure(msg("E107", i=i, image_count=len(images)))
            blocks.append({"type": "image_url", "image_url": {"url": url}})
    system = rule if schema else system_text(rule, rules)
    payload = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": blocks if images else blocks[0]["text"]},
        ],
        "stream": False,
    }
    if schema:
        payload["max_tokens"] = 8192
    headers = {"Authorization": "Bearer " + cfg["key"]} if cfg["key"] else {}
    try:
        with httpx.Client(timeout=180, trust_env=False) as client:
            r = client.post(
                cfg["endpoint"].rstrip("/") + "/chat/completions",
                headers=headers,
                json=payload,
            )
            r.raise_for_status()
            reply = r.json()
            content = (
                reply["choices"][0]["message"]["content"]
                .strip()
                .strip(chr(96))
                .removeprefix("json")
                .strip()
            )
            if schema:
                return schema.model_validate_json(content).model_dump()
            if rules:
                hits = Matches.model_validate_json(content).violations
                if any(
                    h.code not in rules or not h.reason.strip() for h in hits
                ) or len({h.code for h in hits}) != len(hits):
                    raise ValueError(msg("checks.107"))
                return [h.model_dump() for h in hits]
            decision = Decision.model_validate_json(content)
            if not decision.reason.strip():
                raise ValueError()
            return decision.model_dump() | {
                "model": cfg["model"],
                "tokens": (reply.get("usage") or {}).get("total_tokens"),
            }
    except httpx.TimeoutException as ex:
        raise Unavailable(msg("S103")) from ex
    except httpx.HTTPStatusError as ex:
        if images and ex.response.status_code in (400, 413, 422):
            raise Failure(
                msg(
                    "E108",
                    status=ex.response.status_code,
                    image_count=len(images),
                    chars=len(blocks[0]["text"]),
                )
            ) from ex
        raise Unavailable(msg("S101", status=ex.response.status_code)) from ex
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
    ) as ex:
        raise Unavailable(msg("S102")) from ex


def command(*args, timeout=40):
    try:
        proc = subprocess.run(
            list(args),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise Unavailable(msg("checks.146")) from ex
    if proc.returncode:
        raise Failure(msg("checks.148", tool=Path(args[0]).name))
    return proc.stdout


def inspect_apk(path):
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not sdk:
        raise Unavailable(msg("checks.155"))
    versions = sorted(Path(sdk, "build-tools").glob("*"), reverse=True)
    ext = ".exe" if os.name == "nt" else ""
    tools = next(
        (
            d
            for d in versions
            if (d / "lib/apksigner.jar").exists() and (d / ("aapt" + ext)).exists()
        ),
        None,
    )
    if not tools:
        raise Unavailable(msg("checks.167"))
    java = (
        Path(os.environ["JAVA_HOME"], "bin", "java" + ext)
        if os.environ.get("JAVA_HOME")
        else shutil.which("java")
    )
    if not java:
        raise Unavailable(msg("checks.174"))
    command(java, "-jar", tools / "lib/apksigner.jar", "verify", path)
    info = command(tools / ("aapt" + ext), "dump", "badging", path).decode(
        errors="replace"
    )
    pkg = re.search(r"package: name='([\w.]+)'", info)
    launch = re.search(r"launchable-activity: name='([\w.$]+)'", info)
    if not pkg or not launch:
        raise Failure(msg("checks.182"))
    return {"package": pkg[1], "activity": launch[1]}


def attachments(store, root, folder, paths, item, used):
    frames, texts = [], []
    total = sum(Path(name).suffix.lower() in IMAGE_EXT for name in paths)
    if total > MAX_IMAGES:
        raise Failure(msg("E102", total=total, MAX_IMAGES=MAX_IMAGES))
    for i, raw in enumerate(paths):
        ext = Path(raw).suffix.lower()
        if ext not in IMAGE_EXT | TEXT_EXT:
            raise Failure(msg("E103", i=i, raw=raw))
        dest = folder / ("proof-" + str(i) + ext)
        try:
            try:
                snapshot(root, raw, dest, store.path)
            except Failure as e:
                raise Failure(msg("E104", i=i, raw=raw, e=e)) from e
            if ext in IMAGE_EXT:
                try:
                    with Image.open(dest) as im:
                        if im.width * im.height > MAX_PIXELS or im.format not in {
                            "PNG",
                            "JPEG",
                            "WEBP",
                        }:
                            raise Failure(
                                msg("E105", i=i, raw=raw, MAX_PIXELS=MAX_PIXELS)
                            )
                        im.convert("RGB").save(folder / f"screen-{len(frames)}.png")
                    frames.append(raw)
                except (OSError, Image.DecompressionBombError) as exc:
                    raise Failure(msg("E106", i=i, raw=raw)) from exc
            else:
                try:
                    value = dest.read_text("utf-8-sig")
                except UnicodeError as exc:
                    raise Failure(msg("E109", i=i, raw=raw)) from exc
                if not value.strip():
                    raise Failure(msg("E110", i=i, raw=raw))
                used += len(value)
                check_length(used)
                texts.append({"来源": raw, "内容": value})
        finally:
            dest.unlink(missing_ok=True)

    if not frames and not texts:
        raise Failure(msg("E101"))
    item.update(frames=frames, text_evidence=texts)
    return [folder / f"screen-{i}.png" for i in range(len(frames))]


def render(html, folder, steps=(), frames=None):
    if frames is None:
        frames = []
    from playwright.sync_api import Error, sync_playwright

    browser = (
        os.environ.get("VERIFIER_CHROME")
        or shutil.which("chromium")
        or shutil.which("google-chrome")
    )
    if not browser and os.name == "nt":
        browser = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    try:
        with sync_playwright() as pw:
            chrome = pw.chromium.launch(
                executable_path=browser, chromium_sandbox=True, headless=True
            )
            try:
                for w in (390, 340):
                    page = chrome.new_page(
                        viewport={"width": w, "height": 844},
                        service_workers="block",
                        accept_downloads=False,
                    )
                    page.context.route("**/*", lambda r: r.abort())
                    page.set_default_timeout(3500)
                    page.on("popup", lambda popup: popup.close())
                    page.set_content(
                        """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; script-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">"""
                        + html
                    )

                    def capture(label, page=page, w=w):
                        page.wait_for_timeout(300)
                        snap = folder / f"screen-{len(frames)}.png"
                        page.screenshot(path=snap, timeout=8000)
                        frames.append(f"{w}px · {label}")
                        with Image.open(snap) as im:
                            if max(ImageStat.Stat(im.convert("RGB")).stddev) < 2:
                                raise Failure(msg("checks.274", w=w, label=label))
                        if (
                            page.evaluate("document.documentElement.scrollWidth")
                            > w + 1
                        ):
                            raise Failure(msg("checks.279", w=w, label=label))

                    capture("启动")
                    for i, step in enumerate(steps, 1):
                        label = f"{i} · {step}"
                        action, text = step.split(" ", 1)
                        try:
                            locator = (
                                page.get_by_text(text, exact=True)
                                .or_(page.get_by_label(text, exact=True))
                                .filter(visible=True)
                            )
                            if action == "click":
                                locator.click()
                            elif action == "expect":
                                locator.first.wait_for(state="visible")
                                locator.first.scroll_into_view_if_needed()
                                if not locator.first.evaluate("""el=>{
                                    const r=el.getBoundingClientRect();
                                    const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                                    return el.contains(hit) && el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
                                }"""):
                                    raise Failure(msg("checks.301"))
                            else:
                                raise Unavailable(msg("checks.303"))
                        except (Error, Failure) as ex:
                            capture(label + " · 失败")
                            raise Failure(
                                msg("checks.307", w=w, i=i, step=step)
                            ) from ex
                        capture(label)
                    page.close()
            finally:
                chrome.close()
    except Error as ex:
        raise Unavailable(msg("checks.314")) from ex


def snapshot(root, relative, target, private):
    path = Path(relative)
    if (
        not relative
        or path.is_absolute()
        or path.drive
        or ":" in relative
        or ".." in path.parts
        or relative.startswith(("/", "\\"))
    ):
        raise Failure(msg("checks.327"))
    try:
        src = (root / path).resolve(strict=True)
        if (
            not src.is_relative_to(root)
            or src.is_relative_to(private)
            or not src.is_file()
            or src.stat().st_nlink != 1
        ):
            raise Failure(msg("checks.336"))
        if src.suffix.lower() != target.suffix:
            raise Failure(
                msg("M104", expected=target.suffix, actual=src.suffix or "无扩展名")
            )
        limit = (
            512 * 1024 * 1024
            if target.suffix in {".apk", ".mp4", ".zip", ".exe", ".dxf", ".glb", ".obj"}
            else 10 * 1024 * 1024
        )
        if not 0 < src.stat().st_size <= limit:
            raise Failure(msg("M105", size=src.stat().st_size, limit=limit))
        with src.open("rb") as f, target.open("xb") as out:
            shutil.copyfileobj(f, out, 1024 * 1024)
        with target.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError as ex:
        raise Failure(msg("checks.349")) from ex


def prototype_steps(store, root, p, args, folder, item):
    fixed = p["nodes"][p["at"]]["steps"]
    if fixed:
        item["origin"] = "管理员模板"
        return fixed
    if p["code"] not in ("003", "0100"):
        item["origin"] = "仅启动"
        return []
    if len(args.evidence) > 1:
        raise Failure(msg("checks.361"))
    relative = args.evidence[0] if args.evidence else p.get("prototype_plan")
    if not relative:
        raise Failure(msg("checks.365"))
    # Re-read on every render, including retries. Never replay a previous journey.
    temp = folder / "current-plan.md"
    try:
        item["plan_sha256"] = snapshot(root, relative, temp, store.path)
        steps = plan(temp.read_text("utf-8-sig"))
    except Failure as exc:
        raise Failure(msg("checks.373", exc=exc)) from exc
    finally:
        temp.unlink(missing_ok=True)
    item["plan_path"] = relative
    item["origin"] = "最新清单" if steps else "仅启动"
    return steps


def check_length(size):
    if size > MAX_TEXT:
        raise Failure(msg("E111", size=size, MAX_TEXT=MAX_TEXT))


SCOPES = {
    "stage": "ai.stage_contract",
    "plan": "ai.plan",
    "visual": "ai.visual",
    "review": "ai.review",
}


def node_instructions(node):
    routes = node.get("routes")
    if not routes:
        return msg(SCOPES[node["check"]]) + node["rule"], None
    rules = dict(line.split(" ", 1) for line in node["rule"].splitlines())
    prompt = (
        msg("ai.stage", node=node["name"])
        + msg(
            "ai.plan"
            if node["check"] == "stage" and "M1" in node["materials"]
            else SCOPES[node["check"]]
        )
        + ("\n" + node["task"] + "\n" if node["check"] == "stage" else "")
        + msg("ai.scope")
    )
    return prompt, rules


def review_node(cfg, node, material, images=()):
    prompt, rules = node_instructions(node)
    if not rules:
        return judge(cfg, prompt, material, images)
    routes = node["routes"]
    hits = judge(cfg, prompt, material, images, rules=rules)
    result = {
        "phase": "ai",
        "passed": not hits,
        "violations": hits,
        "reason": msg("checks.408"),
    }
    if hits:
        result["return_to"] = min(routes[h["code"]] for h in hits)
        result["reason"] = " / ".join(h["code"] + " " + h["reason"] for h in hits)
    return result


def verify(store, g, p, args, folder, history):
    n = p["nodes"][p["at"]]
    kind = n["check"]
    cfg = store.opt("settings")
    root = Path(p["root"]).resolve()
    item = {"path": args.path, "note": args.note}
    prev = list(p["passed"])

    def latest(kinds):
        return next((v for v in reversed(prev) if v["check"] in kinds), None)

    try:
        if kind in ("obtain", "study", "compare"):
            from .benchmark import verify_benchmark

            return verify_benchmark(store, g, p, args, folder, history)
        if (
            p["code"] in ("007", "0300")
            and kind == "device"
            and not any(Path(s).suffix.lower() in IMAGE_EXT for s in args.evidence)
        ):
            raise Failure("R401 运行验证必须上传实操截图。")
        if kind == "visual" and (args.path or args.evidence):
            raise Failure(msg("V101"))
        if kind in ("plan", "apk", "file") and args.evidence:
            raise Failure(msg("M102"))
        if kind in ("device", "visual") and not args.note.strip():
            raise Failure(msg("M103"))
        if kind == "review" and args.path.lower().endswith(".apk") and args.evidence:
            raise Failure(msg("B104"))
        if kind == "review" and args.path.lower().endswith(".apk") and latest(["apk"]):
            digest = snapshot(root, args.path, folder / "artifact.apk", store.path)
            if digest != latest(["apk"])["sha256"]:
                item["return_to"] = next(
                    i + 1 for i, x in enumerate(prev) if x["check"] == "apk"
                )
                raise Failure(msg("B101"))
            raise Failure(msg("B102"))
        if kind != "visual":
            if not args.path:
                raise Failure(msg("M101"))
            ext = {
                "plan": ".md",
                "review": ".md",
                "apk": ".apk",
                "prototype": ".html",
                "device": ".apk",
            }.get(kind, Path(args.path).suffix.lower())
            if not re.fullmatch(r"\.[a-z0-9]{1,12}", ext):
                raise Failure(msg("checks.455"))
            target = folder / ("artifact" + ext)
            item["sha256"] = snapshot(root, args.path, target, store.path)
        if kind == "prototype":
            steps = prototype_steps(store, root, p, args, folder, item)
            item["checks"] = steps
        if kind == "plan":
            doc = target.read_text("utf-8-sig")
            item.clear()
            if n.get("routes") or p["code"] in ("002", "0400"):
                if not doc.strip() or len(doc) > MAX_TEXT:
                    raise Failure(msg("D101", length=len(doc), MAX_TEXT=MAX_TEXT))
                return review_node(
                    cfg,
                    n,
                    {"用户描述": [m["text"] for m in history], "DSH主张": doc},
                )
            plan(doc)
        elif kind in ["apk", "device"]:
            apk = latest(["apk"])
            if apk and item["sha256"] != apk["sha256"]:
                item["return_to"] = next(
                    i + 1 for i, x in enumerate(prev) if x["check"] == "apk"
                )
                raise Failure(msg("B103"))
            item.update(inspect_apk(target))
            if kind == "device":
                attachments(store, root, folder, args.evidence, item, len(args.note))
        elif kind == "prototype":
            item["frames"] = []
            render(target.read_text("utf8"), folder, steps, item["frames"])
        elif kind == "file":
            if n["pattern"] not in target.read_text("utf8"):
                raise Failure(msg("checks.490"))
        else:
            material = {"用户描述": [m["text"] for m in history], "DSH主张": args.note}
            images = []
            if kind == "review":
                doc = target.read_text("utf-8-sig")
                if not doc.strip() or len(doc) > MAX_TEXT:
                    raise Failure(msg("A101", length=len(doc), MAX_TEXT=MAX_TEXT))
                item["document"] = doc
                material["本次报告"] = doc
                check_length(len(args.note) + len(doc))
                if latest(["device"]) or args.evidence:
                    images = attachments(
                        store,
                        root,
                        folder,
                        args.evidence,
                        item,
                        len(args.note) + len(doc),
                    )
                    material["文字证据"] = item["text_evidence"]
                    material["图片顺序"] = item["frames"]
            else:
                shot = latest(["device", "prototype"])
                if not shot:
                    raise Failure(msg("checks.515"))
                item["source"] = shot["folder"]
                item["frames"] = shot.get("frames", [])
                images = [
                    store.evidence / shot["folder"] / f"screen-{i}.png"
                    for i in range(len(item["frames"]))
                ]
                if not images or not all(f.is_file() for f in images):
                    item["return_to"] = next(
                        i + 1 for i, x in enumerate(prev) if x is shot
                    )
                    raise Failure(msg("V102"))
                material["截图顺序"] = item["frames"]
            return item | review_node(cfg, n, material, images)
        reason = msg("checks.529")
        if kind == "plan":
            reason = msg("checks.531")
        elif kind == "device":
            reason = msg(
                "checks.533",
                images=len(item["frames"]),
                texts=len(item["text_evidence"]),
            )
        elif kind == "prototype":
            reason = (
                msg("checks.536", steps=len(steps), images=len(item["frames"]))
                if steps
                else msg("checks.538")
            )
        return item | {"passed": True, "reason": reason, "phase": "program"}
    except (Failure, UnicodeError) as e:
        reason = str(e) if isinstance(e, Failure) else msg("M106")
        if not re.match(r"^[A-Z]\d{3} ", reason):
            reason = (
                {
                    "plan": "M100",
                    "prototype": "W100",
                    "apk": "B100",
                    "device": "E100",
                    "visual": "V100",
                    "review": "A100",
                }.get(kind, "C100")
                + " "
                + reason
            )
        if kind != "file":
            item.setdefault(
                "return_to",
                3 if p["code"] in ("007", "0300") and p["at"] == 5 else p["at"] + 1,
            )
        return item | {"passed": False, "reason": reason, "phase": "program"}
