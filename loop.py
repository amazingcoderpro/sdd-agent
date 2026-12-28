"""One turn: call the model, run the tools it asks for, feed the results back.

@changelog
| Version | Change | Links |
| v5.0.0 | Truncate tool output before feedback; use readable error type | REQ: v5 context governance TECH: truncate_tool_output single funnel |
| v3.0.0 | Bounded tool loop with exceptions fed back to the model | REQ: v3 tool loop TECH: transactional history commit |
/@changelog

@author charleswwu
"""

import json
from collections.abc import Callable
from typing import Any

from errors import AgentError
from tools import truncate_tool_output


def _trace_args(raw: str) -> str:
    """Hide written content in the call trace so it never reaches the terminal log."""
    try:
        args = json.loads(raw)
        if not isinstance(args, dict):
            return "<无效参数>"
        return json.dumps({key: (f"<文本 {len(value)} 字符>" if key == "content" and isinstance(value, str) else value)
                           for key, value in args.items()}, ensure_ascii=False)[:300]
    except (ValueError, TypeError):
        return "<无效 JSON>"


def run_turn(
    messages: list[dict[str, Any]],
    user_input: str,
    ask_model: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]],
    execute_tool: Callable[[str, str], str],
    tools: list[dict[str, Any]],
    max_rounds: int,
    compact: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
) -> str:
    """At most max_rounds model calls. History is committed once, on success or breaker."""
    history = [*messages, {"role": "user", "content": user_input}]
    for round_number in range(1, max_rounds + 1):
        history = compact(history)
        reply = ask_model(history, tools)
        calls = reply.get("tool_calls") or []
        if not calls:
            answer = reply.get("content")
            if not isinstance(answer, str) or not answer:
                raise AgentError("模型既没有调用工具，也没有返回文字回答。可以换一种说法重试。")
            messages[:] = [*history, {"role": "assistant", "content": answer}]
            return answer
        if len(calls) > 10:
            raise AgentError("模型一次请求了超过 10 个工具调用，已中止本轮以免失控。")
        history.append({"role": "assistant", "content": reply.get("content"), "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            raw = call["function"]["arguments"]
            print(f"[第 {round_number} 轮] {name}({_trace_args(raw)})")
            try:
                output = execute_tool(name, raw)
            except Exception as exc:
                # The model sees the failure so it can fix its arguments; the tool still owns the boundary.
                output = f"工具执行失败：{type(exc).__name__}: {str(exc)[:300]}"
            # Single funnel: no tool, present or future, can push oversized text into history.
            history.append({"role": "tool", "tool_call_id": call["id"],
                            "content": truncate_tool_output(output)})
    message = f"已达到每轮最多 {max_rounds} 次模型调用，工具循环已熔断；本轮任务尚未确认完成。"
    messages[:] = [*history, {"role": "assistant", "content": message}]
    return message
