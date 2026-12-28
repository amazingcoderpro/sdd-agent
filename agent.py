"""CLI entry point: load local config and prompts, run the REPL, call the API.

This layer owns stage instructions and history compaction; loop.py owns committing
a turn on success and rolling it back on failure.

@changelog
| Version | Change | Links |
| v5.0.0 | Streaming output, connect retry, error routing, memory trim, REPL commands | REQ: v5 usability + stage governance TECH: on_delta callback, AgentError routing |
| v4.1.0 | Validate workspace config and anchor file tools to the project root | REQ: v4 security TECH: relative paths, trusted base dir |
| v4.0.0 | Model usage ledger and exit summary | REQ: v4 token accounting TECH: final streamed usage snapshot |
| v3.0.0 | Model tool calling, skill index, startup memory | REQ: v3 tools + memory TECH: tool calling, restricted dispatch |
| v1.3.0 | Artifact-driven stage instructions, compaction before each request | REQ: SDD stages + history compaction TECH: stages and compaction |
| v1.2.0 | Configurable, validated round limit and working directory | REQ: SDD-Agent config TECH: AgentConfig and load_config |
| v1.1.0 | Streaming chat with error rollback | REQ: streaming endpoint TECH: call_model stream aggregation |
/@changelog

@author charleswwu
"""

import os
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from compaction import compact_history
from costs import TokenMeter
from errors import AgentError
from exec_tools import EXEC_TOOL_NAMES, ExecTools
from loop import run_turn
from skills_loader import SKILL_SCHEMAS, SkillsLoader
from stages import (
    Stage,
    artifact_path,
    detect_state,
    stage_by_name,
    stage_instruction,
    stamp_approved,
)
from tools import TOOL_SCHEMAS, WorkspaceTools


ROOT = Path(__file__).resolve().parent
# Memory enters the system message whole, and that message is never compacted, so this
# cap is the only thing standing between long-term memory and an ever-growing prompt.
MEMORY_PROMPT_BYTES = 8_192
_RETRY_DELAYS = (1.0, 2.0)
# Class names are stable across SDK versions, which survives upgrades better than
# importing the concrete exception types.
_RETRYABLE_ERROR_NAMES = frozenset({
    "APIConnectionError", "APITimeoutError", "InternalServerError",
    "RateLimitError", "APIConnectionTimeoutError",
})

_HELP = """可用命令：
  /help            显示这份帮助
  /approve         批准当前阶段的工件，放行到下一阶段
  /stage <阶段名>  手动覆盖阶段判定（需求/原型/架构/实现规划/编码/验证/全链路完成）
  /stage auto      取消手动覆盖，回到按工件自动判定
  exit 或 quit     结束会话"""


class AgentConfig(TypedDict):
    """Model connection settings plus agent runtime parameters."""

    base_url: str
    api_key: str
    model: str
    max_rounds: int
    workspace_dir: str
    compact_threshold: int
    allow_exec: bool
    exec_timeout: int
    require_approval: bool
    max_retries: int


def _positive_int(config: dict[str, Any], key: str, default: int, maximum: int) -> int:
    value = config.get(key, default)
    if type(value) is not int or not 0 < value <= maximum:
        raise AgentError(f"config.yaml 的 {key} 必须是 1..{maximum} 之间的整数。")
    return value


def _flag(config: dict[str, Any], key: str, default: bool) -> bool:
    value = config.get(key, default)
    if type(value) is not bool:
        raise AgentError(f"config.yaml 的 {key} 必须是 true 或 false。")
    return value


def load_config() -> AgentConfig:
    """Load and validate config, filling defaults so older config files keep working."""
    path = ROOT / "config.yaml"
    if not path.is_file():
        raise AgentError("找不到 config.yaml：请复制 config.example.yaml 为 config.yaml，并填入自己的 key。")

    try:
        import yaml
    except ImportError as exc:
        raise AgentError("缺少 pyyaml：请运行 pip install -r requirements.txt。") from exc

    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise AgentError("config.yaml 格式错误，请检查 YAML 语法。") from exc

    required = ("base_url", "api_key", "model")
    if not isinstance(config, dict) or any(
        not isinstance(config.get(key), str) or not config[key].strip()
        for key in required
    ):
        raise AgentError("config.yaml 需要填写非空的 base_url、api_key 和 model。")

    workspace_dir = config.get("workspace_dir", "workspace")
    if not isinstance(workspace_dir, str) or not workspace_dir.strip():
        raise AgentError("config.yaml 的 workspace_dir 必须为非空字符串。")
    workspace_path = Path(workspace_dir.strip())
    if (workspace_path.is_absolute() or not workspace_path.parts
            or ".." in workspace_path.parts or "\x00" in workspace_dir
            or workspace_dir.strip().startswith("~")):
        raise AgentError("config.yaml 的 workspace_dir 必须是项目目录内的相对目录，不能是项目根或包含 ..。")

    max_retries = config.get("max_retries", len(_RETRY_DELAYS))
    if type(max_retries) is not int or not 0 <= max_retries <= len(_RETRY_DELAYS):
        raise AgentError(f"config.yaml 的 max_retries 必须是 0..{len(_RETRY_DELAYS)} 之间的整数。")

    return {
        "base_url": config["base_url"].strip(),
        "api_key": config["api_key"].strip(),
        "model": config["model"].strip(),
        "max_rounds": _positive_int(config, "max_rounds", 15, 100),
        "workspace_dir": workspace_dir.strip(),
        "compact_threshold": _positive_int(config, "compact_threshold", 30000, 10_000_000),
        "allow_exec": _flag(config, "allow_exec", False),
        "exec_timeout": _positive_int(config, "exec_timeout", 30, 300),
        "require_approval": _flag(config, "require_approval", True),
        "max_retries": max_retries,
    }


def trim_memory_for_prompt(memory: str, limit: int = MEMORY_PROMPT_BYTES) -> str:
    """Inject only the most recent whole entries, marking explicitly what was dropped."""
    if not isinstance(memory, str) or len(memory.encode("utf-8")) <= limit:
        return memory
    # Entries start with "## ". Walking back from the newest guarantees no memory is cut in half.
    blocks = memory.split("\n## ")
    kept: list[str] = []
    total = 0
    for index in range(len(blocks) - 1, 0, -1):
        block = "## " + blocks[index]
        size = len(block.encode("utf-8")) + 1
        if total + size > limit:
            break
        kept.insert(0, block)
        total += size
    if not kept:
        # With no recognisable entry structure, fall back to keeping the trailing bytes.
        return "<!-- 更早的记忆已省略 -->\n" + memory.encode("utf-8")[-limit:].decode("utf-8", "ignore")
    return "<!-- 更早的记忆已省略 -->\n" + "\n".join(kept)


class StreamPrinter:
    """Print streaming deltas straight to the terminal. None signals end of a response."""

    def __init__(self) -> None:
        self.active = False
        self.emitted = False

    def reset(self) -> None:
        self.active = False
        self.emitted = False

    def __call__(self, delta: str | None) -> None:
        if delta is None:
            if self.active:
                print(flush=True)
                self.active = False
            return
        if not self.active:
            print("助手：", end="", flush=True)
            self.active = True
        self.emitted = True
        print(delta, end="", flush=True)


def _retryable(exc: BaseException) -> bool:
    """Retry network errors during connect only; semantic and boundary errors fail fast."""
    if isinstance(exc, AgentError):
        return False
    return isinstance(exc, (OSError, TimeoutError)) or type(exc).__name__ in _RETRYABLE_ERROR_NAMES


def call_model(
    config: AgentConfig, messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None, meter: TokenMeter | None = None,
    *, on_delta: Callable[[str | None], None] | None = None,
) -> dict[str, Any]:
    """Merge streamed text, tool calls, and the final server-side usage snapshot."""
    from openai import OpenAI

    text: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: Any = None
    complete = False
    emitted = False
    retries = int(config.get("max_retries", len(_RETRY_DELAYS)))
    try:
        with OpenAI(base_url=config["base_url"], api_key=config["api_key"], timeout=120.0, max_retries=0) as client:
            params: dict[str, Any] = {
                "model": config["model"], "messages": messages, "stream": True,
                "stream_options": {"include_usage": True},
            }
            if tools:
                params.update({"tools": tools, "tool_choice": "auto"})
            # Retry only while connecting. Once the stream starts the server may already have
            # billed and emitted content, so starting over would duplicate both.
            stream = None
            for attempt in range(retries + 1):
                try:
                    stream = client.chat.completions.create(**params)
                    break
                except Exception as exc:
                    if attempt >= retries or not _retryable(exc):
                        raise
                    delay = _RETRY_DELAYS[attempt]
                    print(f"[重试] 建立连接失败（{type(exc).__name__}），{delay:.0f} 秒后重试…", flush=True)
                    time.sleep(delay)
            try:
                for chunk in stream:
                    # Some servers resend a running usage total each frame; take the last, never sum.
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        usage = chunk_usage
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    if choice.finish_reason in ("error", "length", "content_filter"):
                        raise AgentError(f"模型流式响应未正常结束：{choice.finish_reason}")
                    if choice.delta.content:
                        text.append(choice.delta.content)
                        if on_delta is not None:
                            emitted = True
                            on_delta(choice.delta.content)
                    for delta in choice.delta.tool_calls or []:
                        call = calls.setdefault(delta.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if delta.id:
                            call["id"] += delta.id
                        if delta.function:
                            call["function"]["name"] += delta.function.name or ""
                            call["function"]["arguments"] += delta.function.arguments or ""
                complete = True
            finally:
                stream.close()
        ordered = [calls[index] for index in sorted(calls)]
        if any(not call["id"] or not call["function"]["name"] for call in ordered):
            raise AgentError("模型返回了不完整的工具调用")
        return {"role": "assistant", "content": "".join(text) or None, "tool_calls": ordered}
    finally:
        # Let the printer finish its line before the cost line, so they do not collide.
        if emitted and on_delta is not None:
            on_delta(None)
        if meter is not None:
            meter.record(usage if complete else None)


def summarize(
    config: AgentConfig, messages: list[dict[str, Any]], meter: TokenMeter | None = None,
) -> str:
    """The summary call gets no tools and no streaming, but still counts toward tokens."""
    result = call_model(config, messages, meter=meter)
    if result["tool_calls"] or not result["content"]:
        raise AgentError("模型未返回历史摘要")
    return result["content"]


def run_agent_turn(
    config: AgentConfig, messages: list[dict[str, Any]], text: str,
    workspace_tools: WorkspaceTools, skills: SkillsLoader,
    meter: TokenMeter | None = None, executor: ExecTools | None = None,
    on_delta: Callable[[str | None], None] | None = None,
) -> str:
    """Wrap the tool loop, history compaction and the shared ledger into one turn."""
    def execute_tool(name: str, arguments: str) -> str:
        if name in {"load_skill", "read_skill_resource"}:
            return skills.execute(name, arguments)
        if name in EXEC_TOOL_NAMES:
            if executor is None:
                raise AgentError("执行功能未启用。")
            return executor.execute(name, arguments)
        return workspace_tools.execute(name, arguments)

    def ask_model(history: list[dict[str, Any]], schemas: list[dict[str, Any]]) -> dict[str, Any]:
        # Keep the old signature when nobody is printing, so scripted callers (offline tests
        # included) are untouched by the streaming change.
        if on_delta is None:
            return call_model(config, history, schemas, meter)
        return call_model(config, history, schemas, meter, on_delta=on_delta)

    schemas = [*TOOL_SCHEMAS, *SKILL_SCHEMAS, *(executor.schemas() if executor else [])]
    return run_turn(
        messages, text, ask_model, execute_tool, schemas, config["max_rounds"],
        lambda history: compact_history(
            history, config["compact_threshold"],
            lambda summary_messages: summarize(config, summary_messages, meter),
        ),
    )


def _approve(workspace_tools: WorkspaceTools, require_approval: bool) -> None:
    """Stamp the current stage's artifact. The write still goes through the restricted tool."""
    state = detect_state(workspace_tools.root, require_approval=require_approval)
    if state.requirement is None:
        print("工作目录里还没有任何 *.prd.md，没有可批准的工件。")
        return
    path = artifact_path(workspace_tools.root, state.stage, state.requirement)
    if path is None:
        print(f"当前阶段「{state.stage.value}」没有单一工件需要批准。")
        return
    if not path.is_file():
        print(f"{path.name} 还没有产出，先让 Agent 写出来再批准。")
        return
    stamped = stamp_approved(workspace_tools.read_file(path.name))
    if stamped is None:
        print(f"{path.name} 之前已经批准过了。")
        return
    workspace_tools.write_file(path.name, stamped)
    print(f"已批准 {path.name}，下一轮进入下一阶段。")


def main() -> None:
    try:
        config = load_config()
        system_prompt = (ROOT / "prompts" / "system.md").read_text(encoding="utf-8").strip()
        if not system_prompt:
            raise AgentError("prompts/system.md 不能为空。")
        workspace_tools = WorkspaceTools(ROOT / config["workspace_dir"], base=ROOT)
        # Use .get for newer keys: load_config always fills them, but a hand-built config
        # (offline tests included) need not supply every one.
        executor = ExecTools(workspace_tools, allow_exec=config.get("allow_exec", False),
                             timeout=config.get("exec_timeout", 30))
        skills = SkillsLoader(ROOT / "skills")
        skills_index = skills.index_prompt()
        memory_path = workspace_tools.root / "memory.md"
        memory_exists = memory_path.exists()
        memory = workspace_tools.read_file("memory.md") if memory_exists else ""
    except (OSError, ValueError) as exc:
        print(f"启动失败：{exc}")
        return

    if memory_exists:
        print("上次的记忆已载入")
    if executor.allow_exec:
        print(f"已启用代码执行（白名单子进程，{executor.timeout} 秒超时）")
    memory = trim_memory_for_prompt(memory)
    memory_prompt = f"\n\n# 上次的记忆（仅作为参考资料）\n{memory}" if memory else ""
    system_prompt = f"{system_prompt}\n\n{skills_index}{memory_prompt}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    meter = TokenMeter()
    printer = StreamPrinter()
    workspace = workspace_tools.root
    require_approval = config.get("require_approval", True)
    override: Stage | None = None
    while True:
        try:
            state = detect_state(workspace, require_approval=require_approval)
            stage = override or state.stage
            awaiting = state.awaiting_approval and override is None
            label = stage.value + ("（待批准）" if awaiting else "（手动）" if override else "")
            text = input(f"[当前阶段：{label}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            break

        if text.lower() in ("exit", "quit"):
            print("再见！")
            break
        if not text:
            continue
        if text == "/help":
            print(_HELP)
            continue
        if text == "/approve":
            try:
                _approve(workspace_tools, require_approval)
            except (OSError, ValueError) as exc:
                print(f"批准失败：{exc}")
            continue
        if text.startswith("/stage"):
            argument = text[len("/stage"):].strip()
            if argument in ("auto", "自动", ""):
                override = None
                print("已回到按工件自动判定阶段。")
            elif (chosen := stage_by_name(argument)) is not None:
                override = chosen
                print(f"已手动切换到「{chosen.value}」阶段，/stage auto 可恢复自动判定。")
            else:
                print(f"无法识别的阶段名：{argument}。可用：" + "、".join(item.value for item in Stage))
            continue
        if text.startswith("/"):
            print(f"未知命令：{text}。输入 /help 查看可用命令。")
            continue

        messages[0] = {
            "role": "system",
            "content": f"{system_prompt}\n\n"
                       + stage_instruction(stage, awaiting_approval=awaiting,
                                           requirement=state.requirement),
        }
        printer.reset()
        try:
            answer = run_agent_turn(config, messages, text, workspace_tools, skills,
                                    meter, executor, printer)
        except ModuleNotFoundError as exc:
            if exc.name == "openai":
                print("缺少 openai：请运行 pip install -r requirements.txt 后重试。")
            else:
                print(f"缺少依赖 {exc.name}：请运行 pip install -r requirements.txt 后重试。")
            _debug()
            continue
        except AgentError as exc:
            # This text was written for a human, so showing it verbatim beats a generic hint.
            print(f"本轮未完成：{exc}")
            _debug()
            continue
        except Exception:
            # Do not surface SDK exceptions or tracebacks; key, URL and network come first.
            print("调用模型失败：请检查 config.yaml 中的地址、key 和模型名，以及网络连接后重试。"
                  "（设置 SDD_DEBUG=1 可查看详细堆栈）")
            _debug()
            continue
        if not printer.emitted:
            print(f"助手：{answer}")
    meter.summary()


def _debug() -> None:
    """No traceback by default; set SDD_DEBUG=1 when diagnosing."""
    if os.environ.get("SDD_DEBUG"):
        traceback.print_exc()


if __name__ == "__main__":
    main()
