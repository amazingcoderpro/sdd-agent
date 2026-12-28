"""Three-layer lazy skill loading: metadata, body, resources. Startup reads no bodies.

@changelog
| Version | Change | Links |
| v3.0.0 | Skill metadata index plus two lazy-loading tools | REQ: v3 skill loading TECH: frontmatter-only scan |
/@changelog

@author charleswwu
"""

import json
import os
import stat
from pathlib import Path
from typing import Any

import yaml

from errors import AgentError
from tools import MAX_FILE_BYTES, WorkspaceTools, _arguments


SKILL_SCHEMAS = [
    {"type": "function", "function": {"name": "load_skill", "description": "按名称读取某个 skill 的正文（非启动时自动加载）", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "read_skill_resource", "description": "按需读取 skill 目录内的模板或示例文件", "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "path": {"type": "string"}}, "required": ["name", "path"], "additionalProperties": False}}},
]


class SkillsLoader:
    """Index only the name and description from skills/*/skill.md.

    Bodies never enter the always-resident prompt.
    """

    def __init__(self, root: Path):
        self.root = root.absolute()
        self.skills: dict[str, Path] = {}
        self.descriptions: dict[str, str] = {}
        if not self.root.exists():
            return
        if self.root.is_symlink() or not self.root.is_dir():
            raise AgentError("skills 根目录必须是真实目录")
        directories = sorted(self.root.iterdir())
        if len(directories) > 100:
            raise AgentError("skill 目录数超过限制")
        for directory in directories:
            if directory.is_symlink() or not directory.is_dir():
                continue
            try:
                metadata = self._metadata(directory)
            except (OSError, UnicodeError, ValueError, yaml.YAMLError):
                continue
            name, description = metadata.get("name"), metadata.get("description")
            if (isinstance(name, str) and 0 < len(name.strip()) <= 80 and isinstance(description, str)
                    and 0 < len(description.strip()) <= 300 and name not in self.skills):
                self.skills[name] = directory
                self.descriptions[name] = description.strip()

    def _metadata(self, directory: Path) -> dict[str, Any]:
        """Read a bounded slice of YAML frontmatter and never scan the body."""
        fd = WorkspaceTools(directory)._directory(())
        try:
            file_fd = os.open("skill.md", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(file_fd, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return {}
                opening = file.readline(4)
                if opening.strip() != b"---":
                    return {}
                data = bytearray()
                while len(data) < 16_384:
                    line = file.readline(16_384 - len(data))
                    if not line:
                        return {}
                    if line.strip() == b"---":
                        result = yaml.safe_load(data.decode("utf-8"))
                        return result if isinstance(result, dict) else {}
                    data.extend(line)
                return {}
        finally:
            os.close(fd)

    def index_prompt(self) -> str:
        """The system prompt carries the index only; bodies must be requested by tool."""
        if not self.skills:
            return "# 可用技能\n当前没有已索引的 skill。"
        return "# 可用技能（仅名称和描述；需要时使用 load_skill）\n" + "\n".join(
            json.dumps({"name": name, "description": description}, ensure_ascii=False)
            for name, description in self.descriptions.items()
        )

    def load_skill(self, name: str) -> str:
        """Read the skill.md body on first explicit request; resources stay unloaded."""
        if not isinstance(name, str) or name not in self.skills:
            raise AgentError("未找到该 skill")
        text = WorkspaceTools(self.skills[name]).read_file("skill.md")
        if len(text.encode("utf-8")) > MAX_FILE_BYTES or not text.startswith("---\n"):
            raise AgentError("skill.md 格式错误或过大")
        parts = text.split("\n---\n", 1)
        if len(parts) != 2:
            raise AgentError("skill.md 缺少 frontmatter 结束标记")
        return parts[1].strip()

    def read_skill_resource(self, name: str, path: str) -> str:
        """Resources resolve inside the chosen skill only - no reading a sibling skill."""
        if not isinstance(name, str) or name not in self.skills:
            raise AgentError("未找到该 skill")
        if isinstance(path, str) and Path(path).parts == ("skill.md",):
            raise AgentError("skill 正文请使用 load_skill")
        return WorkspaceTools(self.skills[name]).read_file(path)

    def execute(self, name: str, raw_arguments: str) -> str:
        """Constrain model arguments to the declared skill tools and fields."""
        if name == "load_skill":
            args = _arguments(raw_arguments, {"name"})
            return self.load_skill(args["name"])
        if name == "read_skill_resource":
            args = _arguments(raw_arguments, {"name", "path"})
            return self.read_skill_resource(args["name"], args["path"])
        raise AgentError("未知 skill 工具")
