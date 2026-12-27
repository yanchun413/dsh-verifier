"""Template revisions are copied into a run at creation time."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .messages import msg


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    task: str = Field(min_length=1, max_length=3000)
    check: Literal[
        "plan",
        "review",
        "prototype",
        "apk",
        "device",
        "visual",
        "file",
        "obtain",
        "study",
        "compare",
        "stage",
    ]
    materials: dict[str, str] = Field(default_factory=dict)
    links: dict[str, list[str]] = Field(default_factory=dict)
    resources: dict[str, str] = Field(default_factory=dict)
    retain: (
        Literal["none", "benchmark"]
        | dict[str, Literal["document", "note", "images", "texts"]]
    ) = "none"
    rule: str = Field(min_length=1, max_length=4000)
    rollback: int = Field(ge=1)
    routes: dict[str, int] = Field(default_factory=dict)
    pattern: str = Field(default="", max_length=200)
    steps: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def valid_steps(self):
        if "resources" not in self.model_fields_set:
            if self.check in ("plan", "apk"):
                self.resources = {
                    "M101": "请提交工作区内的文件相对路径。",
                    "M102": "本节点只收 path，不收 evidence。",
                }
            if self.check in ("device", "review", "compare"):
                self.resources = {"E102": "附件上限 200 个，其中图片最多 180 张。"}
        for step in self.steps:
            if self.check in ("prototype", "device") and re.fullmatch(
                r"(click|expect) \S[^\r\n]{0,99}", step
            ):
                continue
            if self.check == "device" and re.fullmatch(
                r"tap [0-9]{1,4} [0-9]{1,4}|back|restart|swipe (up|down)", step
            ):
                continue
            raise ValueError(msg("catalog.31"))
        return self


class Template(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(pattern=r"^[0-9]{3,4}$")
    state: Literal["enabled", "disabled", "development"] = "enabled"
    scope: str = Field(default="", max_length=1500)
    name: str = Field(min_length=1, max_length=60)
    priority: int = Field(ge=1, le=99999)
    nodes: list[Node] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def validate_path(self):
        if len(self.code) == 4:
            if self.code == "0000":
                raise ValueError("编号必须大于 0000")
            self.priority = int(self.code)
        for i, n in enumerate(self.nodes):
            if n.rollback > i + 1:
                raise ValueError(msg("catalog.46"))
            if isinstance(n.retain, dict) and (
                self.code in ("007", "0300")
                or not n.retain
                or not set(n.retain) <= n.materials.keys()
                or len(set(n.retain.values())) != len(n.retain)
            ):
                raise ValueError(
                    "C004 入库项必须引用本节点独立材料且来源不可重复，标杆资料使用专用变更审核"
                )
            if n.retain == "benchmark" and (
                self.code not in ("007", "0300") or n.check != "study"
            ):
                raise ValueError("C004 只有标杆了解节点可写入标杆资料库")
            if any(
                not re.fullmatch(r"[A-Z]\d{3}", k) or not v.strip()
                for k, v in n.resources.items()
            ):
                raise ValueError("C005 资源需关联规则编号并提供内容")
            if n.check == "study" and self.code in ("007", "0300"):
                n.retain = "benchmark"
            if n.check == "stage" or n.materials or n.links:
                rules = n.rule.splitlines()
                ids = {line.split(" ", 1)[0] for line in rules}
                if (
                    not n.materials
                    or (
                        n.check == "stage"
                        and (set(n.links) != ids or len(rules) != len(ids))
                    )
                    or any(not re.fullmatch(r"[A-Z][0-9]{3}", k) for k in n.links)
                    or any(
                        not k.strip() or not v.strip() for k, v in n.materials.items()
                    )
                    or any(
                        not v or not set(v) <= n.materials.keys()
                        for v in n.links.values()
                    )
                    or set(n.materials)
                    != {v[0] for v in n.links.values() if len(v) == 1}
                ):
                    raise ValueError(
                        "C002 材料须关联独立验收标准，联合标准须引用已定义的材料。"
                    )
            if n.routes:
                lines = n.rule.splitlines()
                ids = [line.partition(" ")[0] for line in lines]
                if (
                    set(ids) != set(n.routes)
                    or len(ids) != len(n.routes)
                    or not all(
                        re.fullmatch(r"[A-Z][0-9]{3} .+", line) for line in lines
                    )
                    or any(not 1 <= j <= i + 1 for j in n.routes.values())
                    or n.check not in {"plan", "visual", "review", "stage"}
                ):
                    raise ValueError(msg("C001"))
            prior = [x.check for x in self.nodes[:i]]
            if n.check == "device" and "apk" not in prior:
                raise ValueError(msg("catalog.64"))
            if n.check == "visual" and not set(prior).intersection(
                {"device", "prototype"}
            ):
                raise ValueError(msg("catalog.68"))
            if n.check == "file" and not n.pattern.strip():
                raise ValueError(msg("catalog.70"))
        return self


MAX_IMAGES = 180
MAX_PATHS = 200
MAX_TEXT = 600_000
MAX_PIXELS = 20_000_000
MAX_DOCUMENT = 24_000
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
TEXT_EXT = {".txt", ".log", ".json", ".xml", ".md", ".csv", ".py", ".ps1", ".js", ".sh"}
PROOFS = (
    f"evidence 本次证据 1–{MAX_PATHS} 个，图片≤{MAX_IMAGES} 张，每张≤2000万像素，送审编码总长≤2400万字符。"
    f"格式 {' '.join(sorted(IMAGE_EXT | TEXT_EXT))}。"
)
DESCRIPTION = f"本次说明、报告及文字证据合计≤{MAX_TEXT} 字符。"
PLAN_TASK = (
    f"path UTF-8 .md，≤{MAX_DOCUMENT} 字符。## 目标、## 操作步骤、## 预期结果各一次，填写正文。"
    "可附一个 journey，1–8 行 click 名称或 expect 文字，末行 expect。"
)
PLAN_RULE = "M001 检查标题、正文及 journey 格式。"


def default_templates():
    def node(name, task, check, rule, rollback):
        # The same numbered conditions drive the task, reviewer and rollback.
        routes = {}
        if isinstance(rule, dict):
            routes = {k: v[1] for k, v in rule.items()}
            rule = "\n".join(f"{k} {v[0]}" for k, v in rule.items())
        return {
            "name": name,
            "task": task,
            "check": check,
            "rule": rule,
            "rollback": rollback,
            "routes": routes,
        }

    def app(code, title, priority, brief, scope):
        plan = node(brief, scope + "。" + PLAN_TASK, "plan", PLAN_RULE, 1)
        if code == "002":
            plan = node(
                brief,
                f"path 产品方案 .md，1–{MAX_TEXT} 字符。写明用户要求、操作和预期，格式自定。",
                "plan",
                {
                    "D001": ("遗漏用户明确要求的功能，指出原话及缺项。", 1),
                    "D002": ("方案未写明核心操作的起点或动作。", 1),
                    "D003": ("核心操作缺少能观察到的预期结果。", 1),
                },
                1,
            )
        return {
            "code": code,
            "name": title,
            "priority": priority,
            "nodes": [
                plan,
                node(
                    "开发与打包",
                    "path 已签名 .apk。",
                    "apk",
                    "B001 校验签名、包名和启动入口，记录 SHA-256。",
                    2,
                ),
                node(
                    "运行验证",
                    "path 同一 .apk。note 写明安装、启动、操作结果。"
                    + PROOFS
                    + DESCRIPTION,
                    "device",
                    "E001 核对包摘要、说明和证据文件。实际结果交产品验收。",
                    3,
                ),
                node(
                    "产品验收",
                    "path 测试报告 .md，写明操作及结果。"
                    + PROOFS
                    + DESCRIPTION
                    + "不继承证据，可重交同版文件。换包单交新 .apk 回到打包。",
                    "review",
                    {
                        "A001": ("报告未写明所测操作或实际结果。", 4),
                        "A002": (
                            "缺少安装、启动或核心操作的实测依据，标明缺哪一步。自述、源码不能单独作证。",
                            4,
                        ),
                        "A003": ("证据互相矛盾或显示测错版本，指出冲突证据。", 3),
                        "A004": (
                            "实测显示崩溃、入口无效或结果违反用户明确要求。列出证据与偏差。仅缺证据归 A002。",
                            2,
                        ),
                    },
                    4,
                ),
                node(
                    "成果核验",
                    "path 工作目录内最终 .apk，无需上传。",
                    "apk",
                    "B002 复核签名与已验收包 SHA-256。",
                    5,
                ),
            ],
        }

    return [
        {
            "code": "003",
            "name": "原型图设计",
            "priority": 10,
            "nodes": [
                node(
                    "需求与风格",
                    "描述场景、页面关系和设计依据。"
                    + PLAN_TASK
                    + "仅用无副作用的离线路径。",
                    "plan",
                    PLAN_RULE,
                    1,
                ),
                node(
                    "原型渲染",
                    "path 离线单文件 .html，资源内联。",
                    "prototype",
                    "W001 两种宽度检查空白、横向溢出及指定操作。",
                    2,
                ),
                node(
                    "视觉验收",
                    "note 说明截图对应的操作或页面，最多60万字符。仅使用本轮已通过渲染的截图。",
                    "visual",
                    {
                        "V001": ("说明中的页面与截图对应关系不明。", 3),
                        "V002": (
                            "截图中核心按钮或文字被裁切、重叠遮挡或与背景同色。指出图号及控件。",
                            2,
                        ),
                        "V003": (
                            "用户要求展示的入口或结果缺图，或画面仅有占位符。指出要求及缺项。",
                            2,
                        ),
                    },
                    3,
                ),
            ],
        },
        {
            "code": "007",
            "name": "标杆模仿开发",
            "priority": 25,
            "nodes": [
                node(
                    "标杆产品获取",
                    "note 写明名称、平台、版本、来源、运行结果。evidence 提交截图，失败也提交本次实测证据。",
                    "obtain",
                    "R101 核实来源及实际运行结果。",
                    1,
                ),
                node(
                    "标杆产品了解",
                    "evidence 提交各编号开头的 Markdown 文档及配图。用编号标注引用。",
                    "study",
                    "R201 逐份核对资料，五项联合裁决。",
                    2,
                ),
                node(
                    "开发与打包",
                    "path 工作目录内的 .apk",
                    "apk",
                    "B001 验证签名、包名、启动入口。",
                    3,
                ),
                node(
                    "运行验证",
                    "path 同一 .apk，note 描述安装、启动与操作，evidence 提供运行截图和证据。",
                    "device",
                    "R401 核对安装包及运行证据。",
                    4,
                ),
                node(
                    "标杆品质对比验收",
                    "path 本次 .md 实测报告，note 说明范围，evidence 提交对应截图与实测证据。",
                    "compare",
                    "R501 对照当前已通过的标杆资料核验核心玩法和质量。",
                    5,
                ),
                node(
                    "成果核验",
                    "path 最终保存在工作区的 .apk",
                    "apk",
                    "B002 核对签名与 SHA-256。",
                    6,
                ),
            ],
        },
        app("001", "MVP 实现", 20, "最小功能范围", "明确目标用户和最小可用主路径"),
        app(
            "002",
            "完整 APP 实现",
            30,
            "产品与验收方案",
            "",
        ),
        app(
            "004",
            "Bug 修改",
            40,
            "复现与定位",
            "记录实际失败现象、最短复现步骤、根因和回归范围",
        ),
        app(
            "005",
            "功能升级",
            50,
            "增量设计",
            "列明已有行为、新需求、兼容性和旧数据回归要求",
        ),
    ]
