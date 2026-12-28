"""根据 workspace 中的工件即时推导研发阶段，不保存易过期的流程状态。

两条原则：
1. 阶段按**需求名**分组判定，而不是全目录通配。否则第二个需求一进场就会继承
   第一个需求的工件，直接显示「全链路完成」。
2. 工件存在 ≠ 评审通过。默认开启评审门：工件落盘后阶段停在原地，直到它带上
   `<!-- status: approved -->` 标记（REPL 里一条 `/approve` 即可）。

@changelog
| 版本 | 变更说明 | 关联 |
| v5.0.0 | 按需求名分组判定、增加评审门与验证阶段 | REQ: v5 阶段治理 TECH: 活跃需求推导与批准标记 |
| v3.0.0 | 阶段指令接入受限文件工具 | REQ: v3 工具系统 TECH: 工件由工具落盘 |
| v1.0.0 | 增加工件驱动的五阶段判定和按需提示词 | REQ: SDD 五阶段 TECH: 文件扫描与阶段指令 |
/@changelog

@author charleswwu
"""

from enum import Enum
from pathlib import Path
from typing import NamedTuple


class Stage(Enum):
    """公开阶段名称；阶段推进以磁盘工件为准，不依赖会话历史。"""

    REQUIREMENTS = "需求"
    PROTOTYPE = "原型"
    ARCHITECTURE = "架构"
    PLANNING = "实现规划"
    CODING = "编码"
    VERIFICATION = "验证"
    COMPLETE = "全链路完成"


class StageState(NamedTuple):
    """阶段、当前活跃需求，以及「工件已产出但未评审」这一中间态。"""

    stage: Stage
    requirement: str | None
    awaiting_approval: bool


APPROVAL_MARKER = "<!-- status: approved -->"

# 产出该阶段工件的后缀；编码阶段产出的是 src/ 下的代码，单独处理。
_STAGE_SUFFIXES: tuple[tuple[Stage, str], ...] = (
    (Stage.REQUIREMENTS, ".prd.md"),
    (Stage.PROTOTYPE, ".design.html"),
    (Stage.ARCHITECTURE, ".arch.md"),
    (Stage.PLANNING, ".plan.md"),
)
_VERIFY_SUFFIX = ".verify.md"

# 后续阶段的指令仅保存在本地映射中，发送时只选取当前阶段一条。
_STAGE_INSTRUCTIONS = {
    Stage.REQUIREMENTS: "澄清用户需求、范围和验收标准，整理可保存到工作目录中的 *.prd.md 的需求文档草稿；不假称文件已创建。",
    Stage.PROTOTYPE: "基于现有 PRD 讨论交互和页面原型，产出可保存到工作目录中的 *.design.html 的设计内容；不假称文件已创建。",
    Stage.ARCHITECTURE: "基于现有需求和原型确定模块边界、数据流及技术取舍，整理可保存到工作目录中的 *.arch.md 的架构文档；不假称文件已创建。",
    Stage.PLANNING: "基于已有工件拆解可执行的实现步骤、依赖及验证方式，整理可保存到工作目录中的 *.plan.md 的计划；不假称文件已创建。",
    Stage.CODING: "依据已有计划逐步实现代码，使用受限文件工具写入 src/{需求名}/ 的源文件并说明验证方式；仅在工具确认写入后声称已完成。",
    Stage.VERIFICATION: (
        "代码已落盘但尚未验证。先用 check_syntax 静态校验写出的文件；若 run_tests / run_script 可用（需开启 allow_exec），"
        "再实际运行并如实记录结果。然后产出 *.verify.md：用一张表逐条对照 plan.md 的任务 → 实现位置 → 验证方式 → 结论，"
        "未能验证的条目必须标注「未验证」及原因，不要用推测替代证据。"
    ),
    Stage.COMPLETE: "现有工件、代码与验证记录表明全链路已完成。回答用户当前问题，必要时指出仍待人工确认的事项；不要宣称未经验证的结果。",
}

_SOURCE_SUFFIXES = frozenset({
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java",
    ".kt", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".swift",
    ".rb", ".php", ".vue", ".svelte", ".html", ".css", ".sql", ".sh",
})


def _is_approved(path: Path) -> bool:
    """只读工件开头一小段找批准标记，避免为了判定去读整份文档。"""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as file:
            head = file.read(4096)
    except OSError:
        return False
    return APPROVAL_MARKER.lower() in head.lower()


def stamp_approved(text: str) -> str | None:
    """返回盖戳后的文本；已盖过则返回 None。纯字符串处理，不碰磁盘。"""
    if APPROVAL_MARKER.lower() in text[:4096].lower():
        return None
    lines = text.split("\n")
    # 标记若落在 <!DOCTYPE html> 之前会让浏览器进入 quirks 模式，必须后置一行。
    offset = 1 if lines and lines[0].lstrip().lower().startswith("<!doctype") else 0
    lines.insert(offset, APPROVAL_MARKER)
    return "\n".join(lines)


def requirements(workspace: Path) -> list[str]:
    """工作目录内所有需求名，按 PRD 的修改时间从新到旧。"""
    try:
        found = [path for path in workspace.glob("*.prd.md") if path.is_file()]
    except OSError:
        return []
    found.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return [path.name[: -len(".prd.md")] for path in found]


def active_requirement(workspace: Path) -> str | None:
    """最近改动过 PRD 的需求即当前需求；新建 PRD 自然把焦点切过去。"""
    names = requirements(workspace)
    return names[0] if names else None


def artifact_path(workspace: Path, stage: Stage, requirement: str) -> Path | None:
    """该阶段产出物的路径；编码与完成阶段没有单一工件。"""
    for candidate, suffix in _STAGE_SUFFIXES:
        if candidate is stage:
            return workspace / f"{requirement}{suffix}"
    if stage is Stage.VERIFICATION:
        return workspace / f"{requirement}{_VERIFY_SUFFIX}"
    return None


def _has_code(workspace: Path, requirement: str, requirement_count: int) -> bool:
    """优先认 src/{需求名}/；只有一个需求时，src/ 下任意源码都算它的。"""
    roots = [workspace / "src" / requirement]
    if requirement_count <= 1:
        roots.append(workspace / "src")
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in _SOURCE_SUFFIXES:
                continue
            parts = path.relative_to(root).parts
            if any(part.startswith(".") or part == "__pycache__" for part in parts):
                continue
            return True
    return False


def detect_state(
    workspace: Path, requirement: str | None = None, *, require_approval: bool = True,
) -> StageState:
    """从可见工件重新推导阶段；缺上游工件不跳级，未评审不推进。"""
    names = requirements(workspace)
    name = requirement or (names[0] if names else None)
    if name is None:
        return StageState(Stage.REQUIREMENTS, None, False)

    for stage, suffix in _STAGE_SUFFIXES:
        path = workspace / f"{name}{suffix}"
        if not path.is_file():
            return StageState(stage, name, False)
        if require_approval and not _is_approved(path):
            return StageState(stage, name, True)

    if not _has_code(workspace, name, len(names)):
        return StageState(Stage.CODING, name, False)

    verify = workspace / f"{name}{_VERIFY_SUFFIX}"
    if not verify.is_file():
        return StageState(Stage.VERIFICATION, name, False)
    if require_approval and not _is_approved(verify):
        return StageState(Stage.VERIFICATION, name, True)
    return StageState(Stage.COMPLETE, name, False)


def detect_stage(
    workspace: Path, requirement: str | None = None, *, require_approval: bool = True,
) -> Stage:
    """只要阶段本身的旧接口；完整状态用 detect_state。"""
    return detect_state(workspace, requirement, require_approval=require_approval).stage


def stage_by_name(text: str) -> Stage | None:
    """把用户在 /stage 里输入的中文名或英文名解析成阶段。"""
    key = text.strip()
    for stage in Stage:
        if key == stage.value or key.upper() == stage.name:
            return stage
    return None


def stage_instruction(stage: Stage, *, awaiting_approval: bool = False, requirement: str | None = None) -> str:
    """只向本轮模型下发当前阶段的任务，不预告后续阶段指令。"""
    header = f"# 当前阶段：{stage.value}"
    if requirement:
        header += f"（需求：{requirement}）"
    if awaiting_approval:
        return (
            f"{header}\n\n本阶段的工件已经落盘，但尚未通过评审，因此流程停在这里。"
            "请和用户一起复核这份工件：指出可能的缺口、歧义或风险，按反馈修订。"
            "你无法自行批准——只有用户在命令行执行 /approve 才能进入下一阶段。"
            "不要开始下一阶段的工作，也不要声称流程已经推进。"
        )
    return f"{header}\n\n{_STAGE_INSTRUCTIONS[stage]}"
