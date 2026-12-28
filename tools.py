"""受工作目录约束的文件工具、纯 Python 只读命令与静态语法校验。

@changelog
| 版本 | 变更说明 | 关联 |
| v5.0.0 | 截断回灌给模型的工具输出、收紧记忆上限并增加 check_syntax | REQ: v5 上下文与验证 TECH: 输出截断与纯 Python 解析 |
| v4.1.0 | 将工作区根路径锚定到项目目录并拒绝父级链接越界 | REQ: v4 安全防御 TECH: dir_fd 分段打开根路径 |
| v3.0.0 | 增加受限文件读写和只读命令 | REQ: v3 工具系统 TECH: 路径校验与无 shell 执行 |
/@changelog

@author charleswwu
"""

import ast
import errno
import json
import os
import stat
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from errors import AgentError


MAX_FILE_BYTES = 1_000_000
# 磁盘读取上限仍是 1MB，但喂回模型的部分必须远小于上下文窗口，否则下一次
# 请求必然超限：压缩保留最近若干条原文，救不了一条超大的 tool 消息。
MAX_TOOL_OUTPUT_CHARS = 4_000
# 记忆会整段进入 system 提示词，而 system 消息永远不参与历史压缩。
MAX_MEMORY_BYTES = 32_768

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": "read_file", "description": "读取工作目录内的 UTF-8 文本文件", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "write_file", "description": "写入工作目录内的 UTF-8 文本文件；根目录 memory.md 只追加新内容，不覆盖", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "run_command", "description": "仅运行只读命令：ls（列目录）或 python-version（查看 Python 版本）", "parameters": {"type": "object", "properties": {"command": {"type": "string", "enum": ["ls", "python-version"]}, "path": {"type": "string", "description": "ls 相对工作目录的路径，默认 ."}}, "required": ["command"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "check_syntax", "description": "静态校验工作目录内文件的语法，支持 .py / .json / .html；不执行代码", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
]

# 这些标签没有结束标签，出现闭合反而是错误。
_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
# HTML 允许省略这些标签的结束标签，不能把它们的「未闭合」当成错误。
_OPTIONAL_END_HTML_TAGS = frozenset({
    "p", "li", "tr", "td", "th", "option", "dt", "dd",
    "thead", "tbody", "tfoot", "colgroup", "rt", "rp",
})


def truncate_tool_output(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """工具结果在进入对话历史前统一收口，防止一次读取撑爆上下文。"""
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= limit:
        return text
    return (
        text[:limit]
        + f"\n\n…（已截断：原文共 {len(text)} 字符，此处仅返回前 {limit} 字符。"
        "需要其余内容请改用更具体的路径，或说明要确认的片段。）"
    )


def _arguments(value: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    """模型可能生成错误的 JSON 或额外字段，不能依赖 schema 自行约束。"""
    try:
        args = json.loads(value)
    except ValueError as exc:
        raise AgentError(f"工具参数不是合法 JSON：{exc}") from exc
    if not isinstance(args, dict) or not required <= args.keys() or args.keys() - (required | optional):
        raise AgentError("工具参数缺失或包含不支持的字段")
    return args


class _HTMLStructureChecker(HTMLParser):
    """只检查标签配对，不做完整 HTML5 解析；script/style 由基类按 CDATA 处理。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open_tags: list[tuple[str, int]] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[Any]) -> None:
        if tag in _VOID_HTML_TAGS:
            return
        # <p>a<p>b 这类写法合法：同名的可选闭合标签视为被隐式关闭。
        if tag in _OPTIONAL_END_HTML_TAGS and self.open_tags and self.open_tags[-1][0] == tag:
            self.open_tags.pop()
        self.open_tags.append((tag, self.getpos()[0]))

    def handle_startendtag(self, tag: str, attrs: list[Any]) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        line = self.getpos()[0]
        if tag in _VOID_HTML_TAGS:
            self.problems.append(f"第 {line} 行：<{tag}> 是自闭合标签，不应出现 </{tag}>")
            return
        for index in range(len(self.open_tags) - 1, -1, -1):
            if self.open_tags[index][0] != tag:
                continue
            dangling = [name for name, _ in self.open_tags[index + 1:]
                        if name not in _OPTIONAL_END_HTML_TAGS]
            if dangling:
                self.problems.append(
                    f"第 {line} 行：</{tag}> 之前有未闭合的 <{'>、<'.join(dangling)}>")
            del self.open_tags[index:]
            return
        self.problems.append(f"第 {line} 行：</{tag}> 没有对应的开始标签")

    def unclosed(self) -> list[str]:
        return [f"第 {line} 行的 <{tag}> 未闭合"
                for tag, line in self.open_tags if tag not in _OPTIONAL_END_HTML_TAGS]


class WorkspaceTools:
    """以受信任的项目目录为锚点，逐级限制工作区根及文件路径。"""

    def __init__(self, root: Path, *, base: Path | None = None):
        self.root = root.absolute()
        self.base = (base if base is not None else root.parent).absolute()
        try:
            self._root_parts = self.root.relative_to(self.base).parts
        except ValueError as exc:
            raise AgentError("workspace_dir 必须位于项目目录内") from exc
        if not self._root_parts or ".." in self._root_parts or not self.root.resolve().is_relative_to(self.base.resolve()):
            raise AgentError("workspace_dir 必须位于项目目录内，不能指向项目根目录或经链接越界")

    def _safe_path(self, path: str) -> Path:
        """拒绝绝对路径、上跳与符号链接；实际 IO 再用 dir_fd 防替换。"""
        if not isinstance(path, str) or not path or "\x00" in path:
            raise AgentError("路径必须是非空相对路径")
        relative = Path(path)
        if relative.is_absolute() or ".." in relative.parts or path.startswith("~"):
            raise PermissionError("路径越界：只允许操作 workspace 目录内的文件")
        if self.root.is_symlink():
            raise PermissionError("路径越界：workspace 根目录不能是符号链接")
        target = self.root / relative
        if target.is_symlink() or not target.resolve().is_relative_to(self.root.resolve()):
            raise PermissionError("路径越界：只允许操作 workspace 目录内的普通文件（禁止符号链接）")
        return target

    def _directory(self, parts: tuple[str, ...], create: bool = False) -> int:
        """从项目目录逐段打开根目录与子目录，避免父级链接与校验后替换。"""
        fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in (*self._root_parts, *parts):
                if part in ("", "."):
                    continue
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                try:
                    next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise PermissionError("路径越界：workspace 目录链不能包含符号链接或非目录") from exc
                    raise
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def read_file(self, path: str) -> str:
        """限制大小并禁止通过 symlink/hardlink 读取外部敏感文件。"""
        target = self._safe_path(path)
        parent_fd = self._directory(target.relative_to(self.root).parts[:-1])
        try:
            fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
                    raise AgentError("只能读取 workspace 内的普通文本文件（最大 1MB，禁止硬链接）")
                data = file.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    raise AgentError("文件超过 1MB")
                return data.decode("utf-8")
        finally:
            os.close(parent_fd)

    def write_file(self, path: str, content: str) -> str:
        """禁止跟随链接；写入前检查类型，避免修改工作目录外的硬链接。"""
        target = self._safe_path(path)
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise AgentError("内容必须是最大 1MB 的 UTF-8 文本")
        memory = target.relative_to(self.root).parts == ("memory.md",)
        parent_fd = self._directory(target.relative_to(self.root).parts[:-1], create=True)
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(target.name, flags | (os.O_APPEND if memory else 0), 0o600, dir_fd=parent_fd)
            with os.fdopen(fd, "wb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise AgentError("只能写入 workspace 内的普通文件（禁止硬链接）")
                data = content.encode("utf-8")
                if memory:
                    data = (b"\n" if info.st_size else b"") + data
                    if info.st_size + len(data) > MAX_MEMORY_BYTES:
                        raise AgentError(
                            f"记忆文件会超过 {MAX_MEMORY_BYTES // 1024}KB 上限"
                            f"（当前 {info.st_size} 字节，本次追加 {len(data)} 字节）。"
                            "记忆每次都整段进入系统提示词，请先读回 memory.md，"
                            "把陈旧条目合并改写后再写入，而不是继续追加。")
                else:
                    file.truncate(0)
                file.write(data)
            return f"已{'追加' if memory else '写入'} {path}"
        finally:
            os.close(parent_fd)

    def run_command(self, command: str, path: str = ".") -> str:
        """白名单由 Python 实现，绝不启动 shell 或子进程。"""
        if command == "python-version":
            if path != ".":
                raise AgentError("python-version 不接受路径")
            self._safe_path(path)
            return sys.version.split()[0]
        if command != "ls":
            raise AgentError("只允许 ls 和 python-version")
        target = self._safe_path(path)
        fd = self._directory(target.relative_to(self.root).parts)
        try:
            entries = os.listdir(fd)
            if len(entries) > 2000:
                raise AgentError("目录条目过多")
            return "\n".join(sorted(entries))
        finally:
            os.close(fd)

    def check_syntax(self, path: str) -> str:
        """只做静态解析，绝不执行被检查的代码；越界由 read_file 的边界兜住。"""
        suffix = Path(path).suffix.lower()
        text = self.read_file(path)
        if suffix == ".py":
            try:
                ast.parse(text, filename=path)
            except SyntaxError as exc:
                return f"{path} 语法错误：第 {exc.lineno} 行第 {exc.offset} 列 {exc.msg}"
            return f"{path} Python 语法正确（仅静态解析，未执行）"
        if suffix == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                return f"{path} JSON 格式错误：{exc}"
            return f"{path} JSON 格式正确"
        if suffix in (".html", ".htm"):
            checker = _HTMLStructureChecker()
            checker.feed(text)
            checker.close()
            problems = [*checker.problems, *checker.unclosed()]
            if problems:
                return f"{path} 标签结构有问题：\n" + "\n".join(f"- {item}" for item in problems)
            return f"{path} HTML 标签配对正确（仅检查结构，不校验语义或脚本）"
        raise AgentError(f"check_syntax 不支持 {suffix or '无后缀'} 文件，仅支持 .py / .json / .html")

    def execute(self, name: str, raw_arguments: str) -> str:
        """仅按固定名字分派受限工具，不允许模型调用任意 Python 函数。"""
        if name == "read_file":
            args = _arguments(raw_arguments, {"path"})
            return self.read_file(args["path"])
        if name == "write_file":
            args = _arguments(raw_arguments, {"path", "content"})
            return self.write_file(args["path"], args["content"])
        if name == "run_command":
            args = _arguments(raw_arguments, {"command"}, {"path"})
            return self.run_command(args["command"], args.get("path", "."))
        if name == "check_syntax":
            args = _arguments(raw_arguments, {"path"})
            return self.check_syntax(args["path"])
        raise AgentError("未知工具")
