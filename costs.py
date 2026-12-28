"""只按服务端 usage 记录模型请求的输入和输出 token，不推算金额。

@changelog
| 版本 | 变更说明 | 关联 |
| v4.0.0 | 逐次记录 token 用量并汇总当前会话 | REQ: v4 成本统计 TECH: 流式 usage 快照 |
/@changelog

@author charleswwu
"""

from typing import Any


class TokenMeter:
    """仅累计完整请求返回的有效 usage；缺失时明确标记未知。"""

    def __init__(self) -> None:
        self.calls = 0
        self.known_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def record(self, usage: Any) -> None:
        """一笔模型请求只记一次，避免将流中累计用量的各帧重复相加。"""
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
        """退出时只报告已知用量，不把缺失的请求算作零。"""
        unknown = self.calls - self.known_calls
        print(f"本次会话：调模型 {self.calls} 次，"
              f"已知输入 {self.input_tokens} token，已知输出 {self.output_tokens} token"
              + (f"；另有 {unknown} 次用量未知" if unknown else ""))
