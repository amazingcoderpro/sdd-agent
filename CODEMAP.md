# CODEMAP · sdd-site-agent

> 代码地图根索引。每项功能的详页在 [`docs/code-map/`](docs/code-map/)。
>
> **对应版本：v5.0.0 · 生成时间：2026-12-28**
> 行号对应该版本的源码。改动源码后请同步更新本文件，否则它会像 v4 的 CODEMAP 那样悄悄过期
> （上一版声称「6 个核心模块 667 行」，实际已是 7 个模块，且完全漏掉了 v4 的主打功能 `costs.py`）。

## 规模

9 个模块 · 1381 行 · 16 条模块间依赖 · 2 个测试文件 1000 行 / 57 个用例

## 架构速览

```
agent ──┬──▶ compaction ──▶ errors        HUBS（被依赖最多）:
        ├──▶ costs                          errors  (6←)
        ├──▶ errors                         tools   (4←)
        ├──▶ exec_tools ──▶ tools, errors   compaction / costs / exec_tools /
        ├──▶ loop ──────▶ tools, errors     loop / skills_loader / stages (1← each)
        ├──▶ skills_loader ──▶ tools, errors
        ├──▶ stages
        └──▶ tools ─────▶ errors
```

- `agent.py` 是总装配与**唯一的模型出口**；`loop.py` 负责单轮事务；`tools.py` 是最大的工具 hub（文件边界 + 静态校验 + 输出截断）；`errors.py` 是最底层的叶子，只定义 `AgentError`。
- `exec_tools.py` 是**唯一会启动子进程的模块**，默认关闭。

## 功能清单

| # | 功能 | 入口 |
| --- | --- | --- |
| [F01](docs/code-map/F01.md) | 启动配置加载与校验 | `agent.py:load_config():90` |
| [F02](docs/code-map/F02.md) | 系统提示词组装与每轮阶段重建 | `agent.py:main():328` |
| [F03](docs/code-map/F03.md) | 命令行 REPL 交互与退出 | `agent.py:main():328` |
| [F04](docs/code-map/F04.md) | 单轮编排：工具循环 + 压缩接线 | `agent.py:run_agent_turn():275` |
| [F05](docs/code-map/F05.md) | 模型调用唯一出口与流式聚合 | `agent.py:call_model():192` |
| [F06](docs/code-map/F06.md) | 历史摘要调用（压缩专用，无工具） | `agent.py:summarize():265` |
| [F07](docs/code-map/F07.md) | 研发阶段自动判定 | `stages.py:detect_state():142` |
| [F08](docs/code-map/F08.md) | 阶段指令生成与按需下发 | `stages.py:stage_instruction():185` |
| [F09](docs/code-map/F09.md) | 有上限工具循环与事务提交 | `loop.py:run_turn():32` |
| [F10](docs/code-map/F10.md) | 受限文件读取 | `tools.py:read_file():169` |
| [F11](docs/code-map/F11.md) | 受限文件写入（memory.md 追加语义） | `tools.py:write_file():186` |
| [F12](docs/code-map/F12.md) | 只读命令白名单（ls / python-version） | `tools.py:run_command():216` |
| [F13](docs/code-map/F13.md) | 路径穿越与链接攻击防御 | `tools.py:_safe_path():130` |
| [F14](docs/code-map/F14.md) | skill 元数据索引与按需加载 | `skills_loader.py:SkillsLoader():29` |
| [F15](docs/code-map/F15.md) | token 估算与历史压缩 | `compaction.py:compact_history():40` |
| [F16](docs/code-map/F16.md) | 模型用量记账与会话汇总 | `costs.py:TokenMeter():14` |
| [F17](docs/code-map/F17.md) | 工具输出截断（上下文保护） | `tools.py:truncate_tool_output():52` |
| [F18](docs/code-map/F18.md) | 按需求名分组的阶段判定与评审门 | `stages.py:detect_state():142` |
| [F19](docs/code-map/F19.md) | 静态语法校验（不执行代码） | `tools.py:check_syntax():235` |
| [F20](docs/code-map/F20.md) | 可选的白名单子进程执行 | `exec_tools.py:ExecTools():41` |
| [F21](docs/code-map/F21.md) | 记忆增长治理（落盘与注入双上限） | `agent.py:trim_memory_for_prompt():140` |
| [F22](docs/code-map/F22.md) | 流式输出、建连重试与错误分流 | `agent.py:StreamPrinter():161` |
| [F23](docs/code-map/F23.md) | REPL 命令（/help /approve /stage） | `agent.py:_approve():307` |

## 文件 → 功能映射

| 文件 | 承载功能 |
| --- | --- |
| `agent.py` | F01、F02、F03、F04、F05、F06、F21、F22、F23 |
| `tools.py` | F10、F11、F12、F13、F17、F19（分派/参数校验） |
| `stages.py` | F07、F08、F18 |
| `exec_tools.py` | F20 |
| `skills_loader.py` | F14 |
| `loop.py` | F09（含轨迹脱敏 `_trace_args`）、F17（截断调用点） |
| `compaction.py` | F15 |
| `costs.py` | F16 |
| `errors.py` | F22（`AgentError` 是错误分流的依据） |
