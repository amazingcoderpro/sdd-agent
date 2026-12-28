"""Derive the current stage from workspace artifacts, holding no stale process state.

Two principles:
1. Stages are grouped **by requirement name**, not matched by directory-wide globs.
   Otherwise a second requirement inherits the first one's artifacts the moment it
   appears and immediately reports "all stages complete".
2. An artifact existing is not the same as it being approved. With the review gate
   on by default, writing a file leaves the stage where it was until that file
   carries the `<!-- status: approved -->` marker (one `/approve` in the REPL).

@changelog
| Version | Change | Links |
| v5.0.0 | Per-requirement detection, review gate, verification stage | REQ: v5 stage governance TECH: active requirement + approval marker |
| v3.0.0 | Stage instructions wired to the restricted file tools | REQ: v3 tool system TECH: artifacts land through tools |
| v1.0.0 | Artifact-driven five-stage detection and on-demand prompts | REQ: SDD five stages TECH: file scan + stage instruction |
/@changelog

@author charleswwu
"""

from enum import Enum
from pathlib import Path
from typing import NamedTuple


class Stage(Enum):
    """Public stage names. Progress follows artifacts on disk, not conversation history."""

    REQUIREMENTS = "需求"
    PROTOTYPE = "原型"
    ARCHITECTURE = "架构"
    PLANNING = "实现规划"
    CODING = "编码"
    VERIFICATION = "验证"
    COMPLETE = "全链路完成"


class StageState(NamedTuple):
    """Stage, the active requirement, and the "written but not yet approved" in-between."""

    stage: Stage
    requirement: str | None
    awaiting_approval: bool


APPROVAL_MARKER = "<!-- status: approved -->"

# Suffix each stage produces. Coding produces source under src/ and is handled apart.
_STAGE_SUFFIXES: tuple[tuple[Stage, str], ...] = (
    (Stage.REQUIREMENTS, ".prd.md"),
    (Stage.PROTOTYPE, ".design.html"),
    (Stage.ARCHITECTURE, ".arch.md"),
    (Stage.PLANNING, ".plan.md"),
)
_VERIFY_SUFFIX = ".verify.md"

# Later stages live only in this local table; exactly one entry is ever sent.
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
    """Scan a small head slice for the marker rather than reading the whole document."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as file:
            head = file.read(4096)
    except OSError:
        return False
    return APPROVAL_MARKER.lower() in head.lower()


def stamp_approved(text: str) -> str | None:
    """Return the stamped text, or None if already stamped. Pure string work, no disk."""
    if APPROVAL_MARKER.lower() in text[:4096].lower():
        return None
    lines = text.split("\n")
    # A comment before <!DOCTYPE html> throws browsers into quirks mode: insert after it.
    offset = 1 if lines and lines[0].lstrip().lower().startswith("<!doctype") else 0
    lines.insert(offset, APPROVAL_MARKER)
    return "\n".join(lines)


def requirements(workspace: Path) -> list[str]:
    """Every requirement name in the workspace, newest PRD mtime first."""
    try:
        found = [path for path in workspace.glob("*.prd.md") if path.is_file()]
    except OSError:
        return []
    found.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return [path.name[: -len(".prd.md")] for path in found]


def active_requirement(workspace: Path) -> str | None:
    """The most recently touched PRD is the active one, so a new PRD shifts focus."""
    names = requirements(workspace)
    return names[0] if names else None


def artifact_path(workspace: Path, stage: Stage, requirement: str) -> Path | None:
    """Path of the artifact this stage produces; coding and complete have no single one."""
    for candidate, suffix in _STAGE_SUFFIXES:
        if candidate is stage:
            return workspace / f"{requirement}{suffix}"
    if stage is Stage.VERIFICATION:
        return workspace / f"{requirement}{_VERIFY_SUFFIX}"
    return None


def _has_code(workspace: Path, requirement: str, requirement_count: int) -> bool:
    """Prefer src/{requirement}/. With a single requirement, any source under src/ counts."""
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
    """Re-derive the stage from visible artifacts: no skipping ahead, no unapproved advance."""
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
    """Legacy interface returning the stage alone; use detect_state for full state."""
    return detect_state(workspace, requirement, require_approval=require_approval).stage


def stage_by_name(text: str) -> Stage | None:
    """Resolve whatever the user typed after /stage - Chinese label or enum name."""
    key = text.strip()
    for stage in Stage:
        if key == stage.value or key.upper() == stage.name:
            return stage
    return None


def stage_instruction(stage: Stage, *, awaiting_approval: bool = False, requirement: str | None = None) -> str:
    """Send this turn's stage only; never preview instructions for later stages."""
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
