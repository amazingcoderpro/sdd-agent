"""Optional sandboxed subprocess execution: off by default, whitelist only when on.

This is the only module in the project that ever spawns a subprocess. With the
default `allow_exec=False`, `schemas()` returns an empty list - the model cannot
even see that these tools exist, and behaviour matches v4 exactly.

What the boundary actually covers (stated the same way in the README, no overclaim):
- No shell: fixed argv list, and the model may only supply workspace-relative paths.
- cwd locked to the workspace root; paths go through `WorkspaceTools._safe_path` first.
- Minimal environment with `HOME` pointed at a throwaway temp dir, so the API key,
  ~/.netrc and the user site-packages never reach the child.
- A timeout enforced by killing the process group, so nothing is orphaned.
- **Network isolation is NOT claimed**: pure Python cannot portably cut off a child's
  network. Enable this only when you trust the workspace contents.

@changelog
| Version | Change | Links |
| v5.0.0 | Optional whitelisted subprocess execution and test runs | REQ: v5 verification loop TECH: fixed argv, minimal env, process-group timeout |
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
    """Execute only when explicitly enabled; when off, not even the schemas go out."""

    def __init__(self, workspace: WorkspaceTools, *, allow_exec: bool = False, timeout: int = 30):
        self.workspace = workspace
        self.allow_exec = bool(allow_exec)
        if type(timeout) is not int or not 1 <= timeout <= _MAX_TIMEOUT:
            raise AgentError(f"exec_timeout 必须是 1..{_MAX_TIMEOUT} 之间的整数秒。")
        self.timeout = timeout

    def schemas(self) -> list[dict[str, Any]]:
        """Empty list when disabled, so the model has no way to learn these tools exist."""
        return list(EXEC_TOOL_SCHEMAS) if self.allow_exec else []

    def _require_enabled(self) -> None:
        if not self.allow_exec:
            raise AgentError("执行功能已关闭：如需运行代码或测试，请在 config.yaml 中设置 allow_exec: true。")

    def _environment(self, home: str) -> dict[str, str]:
        """Keep only what Python needs to run, so no credential rides along."""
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
        """Fixed argv, no shell, locked cwd, bounded timeout, reaped by process group."""
        self._require_enabled()
        with tempfile.TemporaryDirectory() as home:
            try:
                process = subprocess.Popen(  # noqa: S603 - argv is fixed, no shell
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
        """Kill the whole process group first, so anything the child spawned dies too."""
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
        """Same contract as every other tool: declared names and fields only."""
        if name == "run_script":
            args = _arguments(raw_arguments, {"path"})
            return self.run_script(args["path"])
        if name == "run_tests":
            args = _arguments(raw_arguments, set(), {"path"})
            return self.run_tests(args.get("path", "."))
        raise AgentError("未知执行工具")


EXEC_TOOL_NAMES = frozenset({item["function"]["name"] for item in EXEC_TOOL_SCHEMAS})
