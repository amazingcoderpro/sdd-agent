"""可选的受限子进程执行：默认关闭，开启后只跑白名单命令。

这是整个项目里唯一会启动子进程的模块。默认 `allow_exec=False`，此时
`schemas()` 返回空列表——模型连这两个工具的存在都看不到，行为与 v4 完全一致。

边界说明（README 同步声明，不夸大）：
- 不经过 shell：固定 argv 列表，模型只能提供工作区内的相对路径。
- cwd 锁定在工作区根目录，路径先过 `WorkspaceTools._safe_path`。
- 最小环境变量，`HOME` 指向一次性临时目录：API key、~/.netrc、用户 site-packages
  都不会进入子进程。
- 有超时，并按进程组击杀，避免留下孤儿进程。
- **不保证网络隔离**：纯 Python 无法可移植地断网。只在信任工作区内容时开启。

@changelog
| 版本 | 变更说明 | 关联 |
| v5.0.0 | 增加可选的白名单子进程执行与测试运行 | REQ: v5 验证闭环 TECH: 固定 argv、最小环境与进程组超时 |
/@changelog

@author charleswwu
"""

import os
import signal
import subprocess
import sys
import tempfile
from typing import Any

from errors import AgentError
from tools import WorkspaceTools, _arguments, truncate_tool_output


EXEC_TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": "run_script", "description": "用 Python 运行工作目录内的 .py 脚本并返回输出（有超时，无 shell）", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "run_tests", "description": "在工作目录内运行 unittest 发现到的测试并返回结果（有超时，无 shell）", "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "相对工作目录的测试起始目录，默认 ."}}, "required": [], "additionalProperties": False}}},
]

_MAX_TIMEOUT = 300


class ExecTools:
    """只有显式开启后才真正执行；关闭时连工具声明都不下发。"""

    def __init__(self, workspace: WorkspaceTools, *, allow_exec: bool = False, timeout: int = 30):
        self.workspace = workspace
        self.allow_exec = bool(allow_exec)
        if type(timeout) is not int or not 1 <= timeout <= _MAX_TIMEOUT:
            raise AgentError(f"exec_timeout 必须是 1..{_MAX_TIMEOUT} 之间的整数秒。")
        self.timeout = timeout

    def schemas(self) -> list[dict[str, Any]]:
        """关闭时返回空列表，模型无从得知这两个工具存在。"""
        return list(EXEC_TOOL_SCHEMAS) if self.allow_exec else []

    def _require_enabled(self) -> None:
        if not self.allow_exec:
            raise AgentError("执行功能已关闭：如需运行代码或测试，请在 config.yaml 中设置 allow_exec: true。")

    def _environment(self, home: str) -> dict[str, str]:
        """只保留运行 Python 必需的变量，杜绝把密钥带进子进程。"""
        return {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": home,
            "TMPDIR": home,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        }

    def _run(self, argv: list[str], label: str) -> str:
        """固定 argv、无 shell、限 cwd、限超时，并按进程组回收。"""
        self._require_enabled()
        with tempfile.TemporaryDirectory() as home:
            try:
                process = subprocess.Popen(  # noqa: S603 - argv 固定，无 shell
                    argv,
                    cwd=self.workspace.root,
                    env=self._environment(home),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as exc:
                raise AgentError(f"无法启动子进程：{exc}") from exc
            try:
                stdout, stderr = process.communicate(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                self._kill(process)
                stdout, stderr = process.communicate()
                raise AgentError(
                    f"{label} 超过 {self.timeout} 秒超时，已终止。"
                    "请检查是否有死循环或等待输入的代码。") from None

        parts = [f"{label} 退出码 {process.returncode}"]
        if stdout.strip():
            parts.append(f"--- stdout ---\n{stdout.rstrip()}")
        if stderr.strip():
            parts.append(f"--- stderr ---\n{stderr.rstrip()}")
        if len(parts) == 1:
            parts.append("（无输出）")
        return truncate_tool_output("\n".join(parts))

    @staticmethod
    def _kill(process: "subprocess.Popen[str]") -> None:
        """优先击杀整个进程组，避免子进程自己派生的进程存活。"""
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (OSError, AttributeError):
            process.kill()

    def run_script(self, path: str) -> str:
        self._require_enabled()
        target = self.workspace._safe_path(path)
        if target.suffix.lower() != ".py":
            raise AgentError("run_script 只能运行 .py 脚本；其它文件请用 check_syntax 静态校验。")
        if not target.is_file():
            raise AgentError(f"找不到脚本 {path}")
        relative = target.relative_to(self.workspace.root)
        return self._run([sys.executable, "-E", "-s", "-B", str(relative)], f"运行 {relative}")

    def run_tests(self, path: str = ".") -> str:
        self._require_enabled()
        target = self.workspace._safe_path(path)
        if not target.is_dir():
            raise AgentError(f"{path} 不是工作目录内的目录；run_tests 需要一个测试起始目录。")
        relative = target.relative_to(self.workspace.root)
        return self._run(
            [sys.executable, "-E", "-s", "-B", "-m", "unittest", "discover",
             "-v", "-s", str(relative) or ".", "-t", "."],
            f"测试 {relative or '.'}",
        )

    def execute(self, name: str, raw_arguments: str) -> str:
        """与其它工具一致：只认声明过的名字和字段。"""
        if name == "run_script":
            args = _arguments(raw_arguments, {"path"})
            return self.run_script(args["path"])
        if name == "run_tests":
            args = _arguments(raw_arguments, set(), {"path"})
            return self.run_tests(args.get("path", "."))
        raise AgentError("未知执行工具")


EXEC_TOOL_NAMES = frozenset({item["function"]["name"] for item in EXEC_TOOL_SCHEMAS})
