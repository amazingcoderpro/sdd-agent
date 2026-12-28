"""Record input/output tokens straight from server-side usage. No price math.

@changelog
| Version | Change | Links |
| v4.0.0 | Record usage per call and summarise the session | REQ: v4 cost tracking TECH: final streamed usage snapshot |
/@changelog

@author charleswwu
"""

from typing import Any


class TokenMeter:
    """Only accumulate valid usage from completed requests; mark the rest unknown."""

    def __init__(self) -> None:
        self.calls = 0
        self.known_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def record(self, usage: Any) -> None:
        """One request, one record. Some servers resend a running total on every frame,
        so adding frames up would badly overcount."""
        self.calls += 1
        input_tokens = getattr(usage, "prompt_tokens", None)
        output_tokens = getattr(usage, "completion_tokens", None)
        if (type(input_tokens) is int and input_tokens >= 0
                and type(output_tokens) is int and output_tokens >= 0):
            self.known_calls += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            print(f"[成本] 本次 入{input_tokens} 出{output_tokens} | "
                  f"累计 入{self.input_tokens} 出{self.output_tokens}")
        else:
            print(f"[成本] 本次 入未知 出未知 | "
                  f"累计已知 入{self.input_tokens} 出{self.output_tokens}"
                  "（本次未获得有效 usage）")

    def summary(self) -> None:
        """Report only what is known on exit; a missing usage is not a zero."""
        unknown = self.calls - self.known_calls
        print(f"本次会话：调模型 {self.calls} 次，"
              f"已知输入 {self.input_tokens} token，已知输出 {self.output_tokens} token"
              + (f"；另有 {unknown} 次用量未知" if unknown else ""))
