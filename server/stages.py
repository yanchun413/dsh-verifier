"""Program gates and independent AI passes available to local node scripts."""

import hashlib
import json
import shutil
from pathlib import Path

from . import artifacts, checks, packages
from .catalog import MAX_IMAGES
from .journey import Failure
from .messages import msg


def verdict(reason, **facts):
    return dict(passed=True, phase="program", reason=reason, **facts)


class Stage:
    def __init__(self, db, g, p, args, folder, history):
        self.db, self.group, self.run, self.a, self.folder, self.history = (
            db,
            g,
            p,
            args,
            folder,
            history,
        )
        self.root = Path(p["root"]).resolve()
        self.n = p["nodes"][p["at"]]
        self.users = [m["text"] for m in history]
        self.private = db.path
        self.facts = {}

    def builtin(self, kind):
        if kind != self.n["check"]:
            raise ValueError("incompatible script")
        from types import SimpleNamespace

        store = SimpleNamespace(
            path=self.private, evidence=self.db.evidence, opt=self.db.opt
        )
        view = dict(self.run, root=str(self.root))
        result = checks.verify(
            store, self.group, view, self.a, self.folder, self.history
        )
        for key in ("source", "failures"):
            if key in view:
                self.run[key] = view[key]
        return result

    def file(self, allowed):
        suffix = Path(self.a.path).suffix.lower()
        if suffix not in allowed:
            raise Failure(
                "M101 path 需要工作区内的 " + " / ".join(sorted(allowed)) + " 文件。"
            )
        dest = self.folder / ("artifact" + suffix)
        self.facts["sha256"] = checks.snapshot(
            self.root, self.a.path, dest, self.private
        )
        return dest

    def judge(self, material, images=()):
        if not self.n["routes"]:
            raise ValueError("AI rules missing")
        return checks.review_node(
            self.db.opt("settings"),
            self.n,
            {"用户描述": self.users, "DSH本次举证": material},
            images,
        )

    def plan(self):
        if self.a.evidence:
            raise Failure("M102 方案节点只提交 Markdown。")
        doc = self.file({".md"}).read_text("utf-8-sig")
        if not doc.strip():
            raise Failure("M103 方案正文为空。")
        checks.check_length(len(doc))
        return self.judge({"方案": doc})

    def build(self, kind):
        if self.a.evidence:
            raise Failure("M102 构建节点仅提交成果文件。")
        path = self.file(artifacts.FORMATS[kind])
        info = artifacts.inspect(path, kind)
        return verdict(
            "文件结构检查通过，已记录 SHA-256。", artifact=info, format=path.suffix
        )

    def same(self):
        build = self.run["passed"][1]
        dest = self.file({build["format"]})
        if self.facts["sha256"] != build["sha256"]:
            self.facts["return_to"] = 2
            raise Failure("F401 文件已更换，请重新提交构建。")
        return dest

    def review(self, kind):
        path = self.same()
        if not self.a.note.strip():
            raise Failure("A302 note 缺少实测报告。")
        from types import SimpleNamespace

        images = checks.attachments(
            SimpleNamespace(path=self.private),
            self.root,
            self.folder,
            self.a.evidence,
            self.facts,
            len(self.a.note),
        )
        if len({hashlib.sha256(x.read_bytes()).digest() for x in images}) < 2:
            raise Failure("A303 至少提交两张内容不同的实测截图。")
        if not self.facts["text_evidence"]:
            raise Failure("A304 缺少实测记录或文本附件。")
        names = list(self.facts["frames"])
        if kind in ("video", "comic"):
            if len(images) > MAX_IMAGES - 3:
                raise Failure("E102 视频审核需预留 3 张成片抽帧，最多提交 177 张截图。")
            artifacts.video(path, True)
            for i, t in enumerate(("5%", "50%", "90%")):
                images.append(self.folder / f"sample-{i}.png")
                names.append("实际成片 " + t)
        return self.judge(
            {
                "程序核验": self.run["passed"][1]["artifact"],
                "报告": self.a.note,
                "图片顺序": names,
                "文本附件": self.facts["text_evidence"],
            },
            images,
        )

    def final(self):
        self.same()
        if self.a.evidence:
            raise Failure("M102 核验只需提供最终文件路径。")
        return verdict("最终文件与实测文件 SHA-256 一致。")

    def publish(self, result):
        """Copy only operator-selected, approved materials to a run-scoped manifest."""
        selected = self.n.get("retain")
        if not result["passed"] or not isinstance(selected, dict):
            return
        files = {}
        for mid, source in selected.items():
            if source == "document":
                if Path(self.a.path).suffix.lower() != ".md":
                    raise ValueError("C004 retained document must be Markdown")
                artifact = self.folder / "artifact.md"
                if not artifact.is_file():
                    raise ValueError("C004 document was not checked")
                text = artifact.read_text("utf-8-sig")
                files[mid + ".md"] = dict(type="text", text=text)
            elif source == "note" and self.a.note:
                files[mid + ".txt"] = dict(type="text", text=self.a.note)
            elif source == "texts":
                for j, entry in enumerate(result.get("text_evidence", [])):
                    files[f"{mid}-{j + 1}.txt"] = dict(type="text", text=entry["内容"])
            elif source == "images":
                for j, _ in enumerate(result.get("frames", [])):
                    name = f"screen-{j}.png"
                    if not (self.folder / name).is_file():
                        raise ValueError("C004 missing approved image")
                    files[f"{mid}-{j + 1}.png"] = dict(
                        type="image", folder=self.folder.name, file=name
                    )
        if files:
            (self.folder / "manifest.json").write_text(
                json.dumps({"files": files}, ensure_ascii=False), "utf8"
            )
            result["retained"] = self.folder.name

    def execute(self):
        try:
            result = self.facts | packages.execute(self.db, self.run, self)
            self.publish(result)
            return result
        except (Failure, UnicodeError) as exc:
            return packages.feedback(
                self,
                dict(
                    self.facts,
                    passed=False,
                    phase="program",
                    reason=str(exc) if isinstance(exc, Failure) else msg("M106"),
                ),
            )

    def capture(self, folder):
        """Record raw inputs outside the project. Replays never inspect the live workspace."""
        import os

        if os.name == "nt" and not str(folder).startswith("\\\\?"):
            folder = Path("\\\\?\\" + str(folder.resolve()))
        root = folder / "input"
        root.mkdir(parents=True)
        extra = (
            [self.run["prototype_plan"]]
            if self.n["check"] == "prototype"
            and not self.a.evidence
            and self.run.get("prototype_plan")
            else []
        )
        for name in dict.fromkeys([self.a.path, *self.a.evidence, *extra]):
            if not name:
                continue
            src = Path(name)
            if src.anchor or ".." in src.parts or ":" in name or not src.suffix:
                continue
            out = root / src
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                checks.snapshot(
                    self.root, name, out.with_suffix(src.suffix.lower()), self.db.path
                )
            except (Failure, OSError):
                continue
        locked = {
            k: self.run[k]
            for k in ("code", "name", "nodes", "at", "version", "review_text")
        }
        locked["passed"] = [
            {k: p[k] for k in ("sha256", "format", "artifact") if k in p}
            for p in self.run["passed"]
        ]
        for k in ("decision", "prototype_plan", "failures", "scoring", "source"):
            if k in self.run:
                locked[k] = self.run[k]
        group = {}
        # Only copy prerequisites that this node actually consumes. No prior opinions.
        refs = set()
        if self.n["check"] == "visual":
            for i, prior in enumerate(self.run["passed"]):
                if prior.get("check") in ("device", "prototype"):
                    locked["passed"][i].update(
                        {k: prior[k] for k in ("check", "frames", "folder")}
                    )
                    refs.update(
                        (prior["folder"], f"screen-{j}.png")
                        for j in range(len(prior["frames"]))
                    )
        for i, prior in enumerate(self.run["passed"]):
            if "check" in prior:
                locked["passed"][i]["check"] = prior["check"]
        if self.n["check"] in ("study", "compare", "obtain"):
            from . import benchmark

            product = benchmark.library(self.db, self.group)
            if product:
                group["product"] = self.group["product"]
                refs.add((group["product"], "manifest.json"))
            for entry in [
                *benchmark.listed(product).values(),
                *locked.get("source", {}).get("files", {}).values(),
            ]:
                if entry.get("type") == "image":
                    refs.add((entry["folder"], entry["file"]))
        for sub, name in refs:
            src = self.db.evidence / sub / name
            if src.is_file():
                out = folder / "evidence" / sub / name
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, out)
        locked["root"] = "input"
        sample = {
            "run": locked,
            "group": group,
            "scripts": self.db.opt("scripts." + self.run["version"]),
            "args": self.a.model_dump(include={"path", "note", "evidence"}),
            "history": self.history,
        }
        (folder / "input.json").write_text(
            json.dumps(sample, ensure_ascii=False), "utf8"
        )
