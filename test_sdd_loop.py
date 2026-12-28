"""v5 新增行为的离线回归：输出截断、阶段分组、评审门、验证工具与错误分流。

全部用临时目录和脚本化回复，不连接模型、不访问网络。

@changelog
| 版本 | 变更说明 | 关联 |
| v5.0.0 | 覆盖 v5 的上下文治理、阶段治理与验证闭环 | REQ: v5 全量修复 TECH: 临时工作区与模拟工具循环 |
/@changelog

@author charleswwu
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import agent
from errors import AgentError
from exec_tools import EXEC_TOOL_SCHEMAS, ExecTools
from loop import run_turn
from stages import (
    APPROVAL_MARKER,
    Stage,
    active_requirement,
    detect_stage,
    detect_state,
    stage_by_name,
    stage_instruction,
    stamp_approved,
)
from tools import MAX_MEMORY_BYTES, MAX_TOOL_OUTPUT_CHARS, WorkspaceTools, truncate_tool_output


def call(name, arguments, call_id="call_1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


class WorkspaceCase(unittest.TestCase):
    """提供一个隔离的项目根 + workspace。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.tools = WorkspaceTools(self.base / "workspace", base=self.base)
        self.root = self.tools.root

    def artifact(self, name: str, *, approved: bool = True, body: str = "内容") -> Path:
        text = f"{APPROVAL_MARKER}\n{body}" if approved else body
        self.tools.write_file(name, text)
        return self.root / name


class TruncationTest(WorkspaceCase):
    """一次大读取不能把下一次请求顶出上下文窗口。"""

    def test_long_output_is_truncated_with_marker(self):
        short = "x" * MAX_TOOL_OUTPUT_CHARS
        self.assertEqual(truncate_tool_output(short), short)
        truncated = truncate_tool_output("y" * (MAX_TOOL_OUTPUT_CHARS + 500))
        self.assertIn("已截断", truncated)
        self.assertIn(str(MAX_TOOL_OUTPUT_CHARS + 500), truncated)
        self.assertLess(len(truncated), MAX_TOOL_OUTPUT_CHARS + 200)

    def test_huge_file_never_enters_history_verbatim(self):
        self.tools.write_file("big.txt", "大" * 200_000)
        history = [{"role": "system", "content": "sys"}]
        replies = [
            {"content": None, "tool_calls": [call("read_file", {"path": "big.txt"})]},
            {"content": "读完了", "tool_calls": []},
        ]
        with redirect_stdout(io.StringIO()):
            answer = run_turn(history, "读文件", lambda *_: replies.pop(0),
                              self.tools.execute, [], 3, lambda h: h)
        self.assertEqual(answer, "读完了")
        tool_messages = [item for item in history if item["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertLess(len(tool_messages[0]["content"]), MAX_TOOL_OUTPUT_CHARS + 200)
        self.assertIn("已截断", tool_messages[0]["content"])


class StageProgressionTest(WorkspaceCase):
    """阶段必须按需求名分组推导，并在编码后经过验证才算完成。"""

    def stage(self) -> Stage:
        return detect_stage(self.root, require_approval=False)

    def test_six_stages_advance_one_artifact_at_a_time(self):
        self.tools.write_file("placeholder.txt", "占位")
        self.assertEqual(self.stage(), Stage.REQUIREMENTS)
        self.artifact("待办.prd.md", approved=False)
        self.assertEqual(self.stage(), Stage.PROTOTYPE)
        self.artifact("待办.design.html", approved=False)
        self.assertEqual(self.stage(), Stage.ARCHITECTURE)
        self.artifact("待办.arch.md", approved=False)
        self.assertEqual(self.stage(), Stage.PLANNING)
        self.artifact("待办.plan.md", approved=False)
        self.assertEqual(self.stage(), Stage.CODING)
        self.tools.write_file("src/待办/app.py", "print(1)")
        self.assertEqual(self.stage(), Stage.VERIFICATION)
        self.artifact("待办.verify.md", approved=False)
        self.assertEqual(self.stage(), Stage.COMPLETE)

    def test_second_requirement_does_not_inherit_the_first(self):
        """v4 的缺陷：新需求会直接继承上一个需求的工件显示「全链路完成」。"""
        for name in ("待办.prd.md", "待办.design.html", "待办.arch.md",
                     "待办.plan.md", "待办.verify.md"):
            self.artifact(name, approved=False)
        self.tools.write_file("src/待办/app.py", "print(1)")
        self.assertEqual(self.stage(), Stage.COMPLETE)

        self.artifact("贪吃蛇.prd.md", approved=False)
        self.assertEqual(active_requirement(self.root), "贪吃蛇")
        self.assertEqual(self.stage(), Stage.PROTOTYPE)
        # 旧需求指定名字后仍然是完成态，两个需求互不干扰。
        self.assertEqual(detect_stage(self.root, "待办", require_approval=False), Stage.COMPLETE)

    def test_non_source_files_and_hidden_directories_are_not_code(self):
        for name in ("待办.prd.md", "待办.design.html", "待办.arch.md", "待办.plan.md"):
            self.artifact(name, approved=False)
        self.tools.write_file("src/待办/notes.txt", "不是源码")
        self.tools.write_file("src/待办/__pycache__/app.py", "缓存不算")
        self.tools.write_file("src/待办/.hidden/app.py", "隐藏不算")
        self.assertEqual(self.stage(), Stage.CODING)
        self.tools.write_file("src/待办/app.js", "console.log(1)")
        self.assertEqual(self.stage(), Stage.VERIFICATION)

    def test_single_requirement_still_accepts_flat_src(self):
        """只有一个需求时，src/ 下的代码就是它的——兼容 v4 既有工作区。"""
        for name in ("待办.prd.md", "待办.design.html", "待办.arch.md", "待办.plan.md"):
            self.artifact(name, approved=False)
        self.tools.write_file("src/todo/index.html", "<html></html>")
        self.assertEqual(self.stage(), Stage.VERIFICATION)


class ApprovalGateTest(WorkspaceCase):
    """工件存在不等于评审通过。"""

    def test_unapproved_artifact_holds_the_stage(self):
        self.artifact("待办.prd.md", approved=False)
        state = detect_state(self.root)
        self.assertEqual(state.stage, Stage.REQUIREMENTS)
        self.assertTrue(state.awaiting_approval)
        self.assertEqual(state.requirement, "待办")
        instruction = stage_instruction(state.stage, awaiting_approval=True, requirement="待办")
        self.assertIn("/approve", instruction)
        self.assertIn("尚未通过评审", instruction)

        self.artifact("待办.prd.md", approved=True)
        self.assertEqual(detect_state(self.root).stage, Stage.PROTOTYPE)

    def test_stamp_is_idempotent_and_keeps_doctype_first(self):
        stamped = stamp_approved("# 标题\n正文")
        self.assertTrue(stamped.startswith(APPROVAL_MARKER))
        self.assertIsNone(stamp_approved(stamped))
        html = stamp_approved("<!DOCTYPE html>\n<html></html>")
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertEqual(html.split("\n")[1], APPROVAL_MARKER)

    def test_stage_names_resolve_both_ways(self):
        self.assertEqual(stage_by_name("验证"), Stage.VERIFICATION)
        self.assertEqual(stage_by_name("coding"), Stage.CODING)
        self.assertIsNone(stage_by_name("不存在"))


class CheckSyntaxTest(WorkspaceCase):
    """静态校验必须真的发现错误，且不越界、不执行代码。"""

    def test_python_json_and_html(self):
        self.tools.write_file("ok.py", "def f():\n    return 1\n")
        self.assertIn("语法正确", self.tools.check_syntax("ok.py"))
        self.tools.write_file("bad.py", "def f(:\n")
        self.assertIn("语法错误", self.tools.check_syntax("bad.py"))

        self.tools.write_file("ok.json", '{"a": [1, 2]}')
        self.assertIn("格式正确", self.tools.check_syntax("ok.json"))
        self.tools.write_file("bad.json", '{"a": }')
        self.assertIn("格式错误", self.tools.check_syntax("bad.json"))

        self.tools.write_file("ok.html", "<!DOCTYPE html>\n<html><body><p>你好<br></body></html>")
        self.assertIn("配对正确", self.tools.check_syntax("ok.html"))
        self.tools.write_file("bad.html", "<html><body><div><span></body></html>")
        self.assertIn("未闭合", self.tools.check_syntax("bad.html"))

    def test_inline_script_comparison_is_not_a_tag(self):
        self.tools.write_file("app.html", "<html><body><script>if (a < b) { x(); }</script></body></html>")
        self.assertIn("配对正确", self.tools.check_syntax("app.html"))

    def test_unsupported_suffix_and_escape_are_refused(self):
        self.tools.write_file("note.md", "# 文档")
        with self.assertRaises(AgentError):
            self.tools.check_syntax("note.md")
        with self.assertRaises(PermissionError):
            self.tools.check_syntax("../outside.py")

    def test_dispatch_rejects_extra_fields(self):
        self.tools.write_file("ok.py", "x = 1\n")
        self.assertIn("语法正确", self.tools.execute("check_syntax", '{"path":"ok.py"}'))
        with self.assertRaises(AgentError):
            self.tools.execute("check_syntax", '{"path":"ok.py","extra":1}')


class ExecToolsTest(WorkspaceCase):
    """默认关闭时模型看不到执行工具；开启后仍受超时与环境约束。"""

    def test_disabled_hides_schemas_and_refuses_calls(self):
        executor = ExecTools(self.tools, allow_exec=False)
        self.assertEqual(executor.schemas(), [])
        self.tools.write_file("run.py", "print('hi')")
        with self.assertRaises(AgentError) as caught:
            executor.run_script("run.py")
        self.assertIn("allow_exec", str(caught.exception))

    def test_enabled_runs_script_and_reports_exit_code(self):
        executor = ExecTools(self.tools, allow_exec=True, timeout=30)
        self.assertEqual(len(executor.schemas()), len(EXEC_TOOL_SCHEMAS))
        self.tools.write_file("run.py", "print('工作正常')\n")
        output = executor.run_script("run.py")
        self.assertIn("退出码 0", output)
        self.assertIn("工作正常", output)

        self.tools.write_file("boom.py", "raise SystemExit(3)\n")
        self.assertIn("退出码 3", executor.run_script("boom.py"))

    def test_secrets_do_not_reach_the_subprocess(self):
        executor = ExecTools(self.tools, allow_exec=True, timeout=30)
        self.tools.write_file("env.py", "import os\nprint('|'.join(sorted(os.environ)))\n")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-should-not-leak"}):
            output = executor.run_script("env.py")
        self.assertNotIn("OPENAI_API_KEY", output)
        self.assertNotIn("sk-should-not-leak", output)
        self.assertIn("PATH", output)

    def test_timeout_is_enforced(self):
        executor = ExecTools(self.tools, allow_exec=True, timeout=1)
        self.tools.write_file("loop.py", "while True:\n    pass\n")
        with self.assertRaises(AgentError) as caught:
            executor.run_script("loop.py")
        self.assertIn("超时", str(caught.exception))

    def test_only_python_scripts_and_in_bounds_paths(self):
        executor = ExecTools(self.tools, allow_exec=True)
        self.tools.write_file("page.html", "<html></html>")
        with self.assertRaises(AgentError):
            executor.run_script("page.html")
        with self.assertRaises(PermissionError):
            executor.run_script("../escape.py")
        with self.assertRaises(AgentError):
            ExecTools(self.tools, allow_exec=True, timeout=0)

    def test_run_tests_discovers_workspace_tests(self):
        executor = ExecTools(self.tools, allow_exec=True, timeout=60)
        self.tools.write_file(
            "test_sample.py",
            "import unittest\n\n\nclass T(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertEqual(1, 1)\n",
        )
        output = executor.run_tests(".")
        self.assertIn("退出码 0", output)
        self.assertIn("test_ok", output)


class MemoryGovernanceTest(WorkspaceCase):
    """记忆整段进系统提示词，必须同时限制落盘大小和注入大小。"""

    def test_append_beyond_cap_is_refused_with_guidance(self):
        self.tools.write_file("memory.md", "开始")
        with self.assertRaises(AgentError) as caught:
            self.tools.write_file("memory.md", "大" * MAX_MEMORY_BYTES)
        self.assertIn("合并改写", str(caught.exception))
        # 失败不得破坏已有内容。
        self.assertEqual(self.tools.read_file("memory.md"), "开始")

    def test_trim_keeps_whole_recent_entries(self):
        entries = [f"## 条目 {index}\n" + "正文" * 200 for index in range(20)]
        memory = "\n".join(entries)
        trimmed = agent.trim_memory_for_prompt(memory, limit=2_000)
        self.assertLessEqual(len(trimmed.encode("utf-8")), 2_000 + len("<!-- 更早的记忆已省略 -->\n"))
        self.assertIn("更早的记忆已省略", trimmed)
        self.assertIn("## 条目 19", trimmed)
        self.assertNotIn("## 条目 0\n", trimmed)
        # 保留下来的条目都是完整的，不会从中间被切断。
        for block in trimmed.split("\n## ")[1:]:
            self.assertIn("正文" * 200, block)

    def test_short_memory_is_untouched(self):
        self.assertEqual(agent.trim_memory_for_prompt("## 只有一条\n短"), "## 只有一条\n短")


class StreamPrinterTest(unittest.TestCase):
    """流式打印只在首个增量前加前缀，结束信号负责收尾换行。"""

    def test_prefix_once_then_newline_on_end(self):
        printer = agent.StreamPrinter()
        out = io.StringIO()
        with redirect_stdout(out):
            printer("你")
            printer("好")
            printer(None)
            printer(None)
        self.assertEqual(out.getvalue(), "助手：你好\n")
        self.assertTrue(printer.emitted)
        printer.reset()
        self.assertFalse(printer.emitted)


class ReplCase(unittest.TestCase):
    """驱动 main() 的公共脚手架；本身不含用例。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "prompts").mkdir()
        (self.root / "prompts" / "system.md").write_text("系统提示词", encoding="utf-8")
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.config = {"base_url": "https://example.invalid/v1", "api_key": "placeholder",
                       "model": "test", "max_rounds": 3, "compact_threshold": 30000,
                       "workspace_dir": "workspace"}

    def run_main(self, inputs, **patches):
        """返回 stdout；每轮的阶段提示符另存到 self.prompts（它走 input() 不进 stdout）。"""
        out = io.StringIO()
        self.prompts = []
        pending = iter([*inputs, "exit"])

        def fake_input(prompt=""):
            self.prompts.append(prompt)
            return next(pending)

        with (patch.object(agent, "ROOT", self.root),
              patch.object(agent, "load_config", return_value=self.config),
              patch("builtins.input", fake_input),
              redirect_stdout(out)):
            if patches:
                with patch.object(agent, "run_agent_turn", **patches):
                    agent.main()
            else:
                agent.main()
        return out.getvalue()


class ReplCommandTest(ReplCase):
    """/approve 与 /stage 不经过模型，直接作用于磁盘与本轮阶段。"""

    def test_approve_stamps_current_artifact(self):
        prd = self.workspace / "待办.prd.md"
        prd.write_text("# 待办\n需求正文", encoding="utf-8")
        output = self.run_main(["/approve"])
        self.assertIn("已批准 待办.prd.md", output)
        self.assertIn(APPROVAL_MARKER, prd.read_text(encoding="utf-8"))
        self.assertIn("需求正文", prd.read_text(encoding="utf-8"))
        self.run_main([])
        self.assertIn("[当前阶段：原型]", self.prompts[0])

    def test_approve_reports_when_nothing_to_approve(self):
        self.assertIn("没有可批准的工件", self.run_main(["/approve"]))

    def test_stage_override_and_reset(self):
        output = self.run_main(["/stage 编码", "/stage auto", "/stage 不存在"])
        self.assertIn("已手动切换到「编码」阶段", output)
        self.assertIn("[当前阶段：需求]", self.prompts[0])
        self.assertIn("[当前阶段：编码（手动）]", self.prompts[1])
        self.assertIn("[当前阶段：需求]", self.prompts[2])
        self.assertIn("已回到按工件自动判定阶段", output)
        self.assertIn("无法识别的阶段名", output)

    def test_help_and_unknown_command(self):
        output = self.run_main(["/help", "/nope"])
        self.assertIn("/approve", output)
        self.assertIn("未知命令：/nope", output)


class ErrorRoutingTest(ReplCase):
    """可读错误原文透出，其它异常只给通用提示。"""

    def test_agent_error_is_shown_verbatim(self):
        output = self.run_main(["你好"], side_effect=AgentError("模型既没有调用工具，也没有返回文字回答。"))
        self.assertIn("本轮未完成：模型既没有调用工具", output)
        self.assertNotIn("请检查 config.yaml", output)

    def test_unexpected_error_falls_back_to_generic_hint(self):
        output = self.run_main(["你好"], side_effect=RuntimeError("内部细节不应外泄"))
        self.assertIn("调用模型失败：请检查 config.yaml", output)
        self.assertNotIn("内部细节不应外泄", output)

    def test_missing_dependency_points_at_requirements(self):
        output = self.run_main(["你好"], side_effect=ModuleNotFoundError(name="openai"))
        self.assertIn("pip install -r requirements.txt", output)

    def test_debug_env_reveals_traceback(self):
        with patch.dict(os.environ, {"SDD_DEBUG": "1"}):
            buffer = io.StringIO()
            with patch.object(sys, "stderr", buffer):
                self.run_main(["你好"], side_effect=RuntimeError("内部细节"))
        self.assertIn("RuntimeError", buffer.getvalue())


class FullCycleTest(ReplCase):
    """脚本化走完一整轮 SDD：每个阶段落盘一件工件，评审通过才放行。"""

    ARTIFACTS = {
        "需求": ("待办.prd.md", "# 待办清单\n## 验收标准\n1. 可以新增一条待办"),
        "原型": ("待办.design.html", "<!DOCTYPE html>\n<html><body><p>原型</p></body></html>"),
        "架构": ("待办.arch.md", "# 架构\n单文件、零依赖"),
        "实现规划": ("待办.plan.md", "# 计划\n- T1 数据层\n- T2 视图层"),
        "编码": ("src/待办/app.py", "def add(todo):\n    return todo\n"),
        "验证": ("待办.verify.md", "# 验证记录\n| 任务 | 结论 |\n| --- | --- |\n| T1 | 已实现 |"),
    }

    def test_full_cycle_requires_approval_at_every_document_stage(self):
        written: list[str] = []

        def fake_call_model(config, history, schemas=None, meter=None, **kwargs):
            if history[-1]["role"] == "tool":
                return {"role": "assistant", "content": "本阶段完成", "tool_calls": []}
            system = history[0]["content"]
            stage = next(name for name in self.ARTIFACTS if f"当前阶段：{name}" in system)
            path, body = self.ARTIFACTS[stage]
            written.append(stage)
            return {"role": "assistant", "content": None,
                    "tool_calls": [call("write_file", {"path": path, "content": body})]}

        inputs = ["写需求", "/approve", "做原型", "/approve", "定架构", "/approve",
                  "拆计划", "/approve", "写代码", "做验证", "/approve"]
        with patch.object(agent, "call_model", side_effect=fake_call_model):
            output = self.run_main(inputs)

        self.assertEqual(written, ["需求", "原型", "架构", "实现规划", "编码", "验证"])
        # 编码阶段没有单一工件，/approve 不适用；其余每一步都必须经过批准。
        self.assertEqual(output.count("已批准"), 5)
        stages_seen = [prompt.split("：", 1)[1].split("]")[0] for prompt in self.prompts]
        self.assertEqual(stages_seen[0], "需求")
        self.assertEqual(stages_seen[-1], "全链路完成")
        self.assertIn("需求（待批准）", stages_seen)
        self.assertIn("验证", stages_seen)

        prd = (self.workspace / "待办.prd.md").read_text(encoding="utf-8")
        self.assertTrue(prd.startswith(APPROVAL_MARKER))
        self.assertIn("可以新增一条待办", prd)
        design = (self.workspace / "待办.design.html").read_text(encoding="utf-8")
        self.assertTrue(design.startswith("<!DOCTYPE html>"))
        self.assertTrue((self.workspace / "src" / "待办" / "app.py").is_file())
        self.assertTrue((self.workspace / "待办.verify.md").is_file())

    def test_second_requirement_restarts_the_cycle(self):
        """第一个需求完成后提出第二个需求，必须回到需求阶段而不是继承完成态。"""
        for path, body in self.ARTIFACTS.values():
            target = self.workspace / path
            target.parent.mkdir(parents=True, exist_ok=True)
            marker = "" if path.endswith(".py") else f"{APPROVAL_MARKER}\n"
            target.write_text(marker + body, encoding="utf-8")
        self.run_main([])
        self.assertIn("[当前阶段：全链路完成]", self.prompts[0])

        (self.workspace / "贪吃蛇.prd.md").write_text("# 贪吃蛇", encoding="utf-8")
        self.run_main([])
        self.assertIn("[当前阶段：需求（待批准）]", self.prompts[0])


if __name__ == "__main__":
    unittest.main()
