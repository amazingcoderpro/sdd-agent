#!/usr/bin/env python3
"""在 PTY 里驱动 agent.py，按脚本逐字符输入，录出可复现的真实演示。

录制的是**真实会话**：真的调用模型、真的写文件、真的推进阶段。本脚本只负责
替人敲键盘，不伪造任何输出。

用法：
    # 先把 config.yaml 的 workspace_dir 指向一个空目录
    asciinema rec --window-size 100x30 -c "python3 scripts/record-demo.py" demo.cast
    agg --speed 3 --idle-time-limit 1.2 --theme asciinema demo.cast demo.gif

调试（不录制、不调模型）：
    python3 scripts/record-demo.py --dry-run
"""

import fcntl
import os
import pty
import select
import struct
import sys
import termios
import time


COLS, ROWS = 100, 30
PROMPT_SUFFIX = "] > "
TYPE_DELAY = 0.045      # 每个字符之间的停顿，模拟真人打字
THINK_DELAY = 0.9       # 看到提示符后先“想一下”再开始敲
PYTHON = "venv/bin/python"

STEPS = [
    "做一个番茄钟网页：能开始、暂停、重置，25 分钟工作 5 分钟休息。"
    "直接写入 pomodoro.prd.md，默认假设先自己定，不用问我。",
    "/approve",
    "exit",
]
DRY_RUN_STEPS = ["/help", "/stage 编码", "/stage auto", "exit"]


def set_window_size(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def type_line(fd: int, text: str) -> None:
    """逐字符写入，让 PTY 回显出打字过程。"""
    for char in text:
        os.write(fd, char.encode("utf-8"))
        time.sleep(TYPE_DELAY)
    time.sleep(0.25)
    os.write(fd, b"\r")


def run(steps: list[str]) -> int:
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm-256color"
        os.environ["PYTHONUNBUFFERED"] = "1"
        os.execv(PYTHON, [PYTHON, "agent.py"])

    set_window_size(fd, ROWS, COLS)
    pending = list(steps)
    tail = ""
    armed_at = None

    while True:
        readable, _, _ = select.select([fd], [], [], 0.15)
        if readable:
            try:
                data = os.read(fd, 8192)
            except OSError:
                break
            if not data:
                break
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            tail = (tail + data.decode("utf-8", "replace"))[-200:]
            if pending and tail.endswith(PROMPT_SUFFIX):
                armed_at = time.monotonic()      # 提示符出现，准备输入
        elif pending and armed_at and time.monotonic() - armed_at >= THINK_DELAY:
            # 输出安静下来之后才开始敲，避免打断仍在流式输出的回答
            type_line(fd, pending.pop(0))
            armed_at, tail = None, ""

    os.close(fd)
    return os.waitpid(pid, 0)[1]


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    if not os.path.isfile("agent.py"):
        sys.exit("请在项目根目录运行。")
    sys.exit(0 if run(DRY_RUN_STEPS if dry else STEPS) == 0 else 1)
