# sdd-agent

[![CI](https://github.com/amazingcoderpro/sdd-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/amazingcoderpro/sdd-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**一个小到能一口气读完的编码 Agent——1400 行，零框架，两个依赖。**

多数「手写 agent」教程停在 `chat.completions` 外面套一个 `while` 循环。这个项目往下走到了真正会咬人的部分：扛得住符号链接与 TOCTOU 替换的文件沙箱、失败能干净回滚的工具循环、不会悄悄撑爆的上下文，以及一道 Agent 自己打不开的人工评审门。

它把一个需求按六个阶段推进——**需求 → 原型 → 架构 → 实现规划 → 编码 → 验证**——每个阶段的产物都是磁盘上的真实文件。阶段机没有状态变量：每轮重新扫描工作目录推导出当前阶段。

![sdd-agent 演示](docs/demo.gif)

> 这段录制是**真实会话**，不是摆拍：真的调用模型、真的分派工具、真的写文件、真的被评审门拦住。[`scripts/record-demo.py`](scripts/record-demo.py) 可以复现。

📖 [English](README.md)

```
需求 → 原型 → 架构 → 实现规划 → 编码 → 验证 → 全链路完成
 ↓      ↓      ↓       ↓          ↓       ↓
*.prd  *.design  *.arch  *.plan   src/   *.verify
 .md     .html     .md     .md     代码     .md
```

> 想直接看它产出什么：[`examples/todo-app/`](examples/todo-app/) 是一次真实会话跑出来的完整产物。

## 主流程

从启动到一轮对话落盘的完整实现路径。四条泳道分别是命令行、Agent 运行时、受限工具边界，以及磁盘上的工件与上下文。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/main-flow-dark.svg">
  <img alt="sdd-agent 主流程：从启动到一轮对话落盘" src="docs/main-flow.svg">
</picture>

两个容易被忽略的点：**工具写出的工件决定下一轮的阶段**（图中底部那条回边），而不是会话里的状态变量；模型与工具的循环有 `max_rounds` 熔断，而对话历史只在模型给出回答或触发熔断时才一次性提交，中途失败整轮回滚。

### 分步讲解（自动播放）

12 个节拍走完上面这张图，镜头跟着当前步骤移动。纯 CSS 动画，在 GitHub 页面上直接播放，不需要点开任何东西。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/main-flow-story-dark.svg">
  <img alt="sdd-agent 主流程分步讲解：启动装配 → 阶段判定 → 模型与工具循环 → 工件落盘" src="docs/main-flow-story.svg">
</picture>

想自己点着看：[`docs/main-flow.html`](docs/main-flow.html) 是自包含的交互版（单文件、无外链），可以点节点跳到对应源码行、搜索、聚焦某条路径、切换明暗与播放。GitHub 上直接点开只会显示源码，用 [htmlpreview](https://htmlpreview.github.io/?https://raw.githubusercontent.com/amazingcoderpro/sdd-agent/main/docs/main-flow.html) 打开，或者 clone 之后用浏览器打开即可。

## v5 变更

这一版集中修掉了一轮代码评审暴露的问题，分三类。

**会在正常使用中触发的缺陷**

- **工具输出截断**：此前 `read_file` 能把 1MB 文本原样塞进对话历史，下一次请求必然超出上下文。现在所有工具结果在进入历史前统一截断到 4000 字符并标注原始长度。磁盘读取上限仍是 1MB——截断的是喂给模型的部分，不是文件能力。
- **错误分类**：此前任何异常都显示成「请检查 config.yaml 的地址和 key」，连「模型返回了空回答」也一样。现在区分依赖缺失、可读错误（原文透出）和未预期异常，并支持 `SDD_DEBUG=1` 打印堆栈。
- **记忆治理**：`memory.md` 整段进入系统提示词，而系统消息永远不参与历史压缩。现在落盘上限 32KB，注入提示词时只保留最近 8KB 的**完整条目**。
- **多需求支持**：此前阶段判定用 `*.prd.md` 通配符，第二个需求一进场就继承前一个的工件、直接显示「全链路完成」。现在按需求名分组判定，新建 PRD 会把焦点切过去并从需求阶段重新开始。

**SDD 闭环**

- **评审门**：工件落盘 ≠ 评审通过。默认开启后流程停在原阶段，Agent 转为协助复核，直到用户执行 `/approve`。Agent 无权批准自己的产物。
- **验证阶段**：新增第六个阶段。`check_syntax` 做纯 Python 静态校验（默认开启，不起子进程）；开启 `allow_exec` 后额外提供 `run_script` / `run_tests`。产物 `*.verify.md` 是一张 `计划任务 → 实现位置 → 验证方式 → 结论` 的追溯表。
- **内置 skill**：此前 `skills/` 目录根本不存在，整套三层加载机制空转。现在附带 `prd-review` 和 `code-verify` 两个可用 skill。

**体验与工程化**

- 流式输出（此前已经 `stream=True`，却只在最后一次性打印）、建连重试、`/help` `/approve` `/stage` 命令。
- 新增 `.gitignore`、`requirements.txt`、`pyproject.toml`、MIT LICENSE、GitHub Actions CI。
- 测试从 24 个增加到 **57 个**，新增覆盖截断、阶段分组、评审门、验证工具、记忆上限和错误分流。

## 快速开始

```bash
git clone https://github.com/amazingcoderpro/sdd-agent.git
cd sdd-agent

python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

cp config.example.yaml config.yaml   # 填入你的 base_url / api_key / model
python agent.py
```

需要 Python 3.11+。任何 OpenAI 兼容的 Chat Completions 服务都可以，前提是**支持流式 tool calling**。

```
上次的记忆已载入
[当前阶段：需求] > 做一个待办清单网页
[第 1 轮] write_file({"path": "待办清单.prd.md", "content": "<文本 7488 字符>"})
助手：已写出需求文档，包含 20 条验收标准……
[成本] 本次 入3821 出1204 | 累计 入3821 出1204
[当前阶段：需求（待批准）] > /approve
已批准 待办清单.prd.md，下一轮进入下一阶段。
[当前阶段：原型] >
```

## 命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 显示命令列表 |
| `/approve` | 批准当前阶段的工件，放行到下一阶段 |
| `/stage <阶段名>` | 手动覆盖阶段判定（需求/原型/架构/实现规划/编码/验证/全链路完成） |
| `/stage auto` | 取消覆盖，回到按工件自动判定 |
| `exit` / `quit` | 结束会话并打印本次 token 汇总 |

## 阶段如何推进

每轮输入前重新扫描工作目录，**按当前需求名**逐级检查：

1. `{需求名}.prd.md` 不存在 → 需求阶段
2. 存在但未批准 → 停在需求阶段，Agent 协助复核
3. 已批准 → 进入原型阶段，以此类推
4. 四份文档齐备且批准后 → 编码阶段，代码写入 `src/{需求名}/`
5. 有代码但无 `{需求名}.verify.md` → 验证阶段
6. 验证记录批准后 → 全链路完成

「当前需求」= PRD 修改时间最新的那个。兼容性：工作区里只有一个需求时，`src/` 下任意位置的源码都算它的（这正是 `examples/todo-app` 的 `src/todo/` 布局能被识别的原因）。

批准标记是文件里的一行 `<!-- status: approved -->`，在 Markdown 和 HTML 里都不可见。`/approve` 会自动插入它——对 `.design.html` 会插在 `<!DOCTYPE html>` **之后**，否则浏览器会进入 quirks 模式。

## 工具循环与安全边界

单轮内模型最多被调用 `max_rounds` 次；每次可以请求多个工具（上限 10 个），逐个执行后把结果回灌，直到模型直接回答或熔断。**对话历史只在成功或熔断时一次性提交**，中途失败整轮回滚，不留下半截状态。

### 默认工具（始终可用）

| 工具 | 边界 |
| --- | --- |
| `read_file` | 工作目录内，最大 1MB，拒绝符号链接与硬链接 |
| `write_file` | 同上；根目录 `memory.md` 只追加不覆盖，32KB 上限 |
| `run_command` | 只有 `ls` 和 `python-version`，**纯 Python 实现，不启动 shell 或子进程** |
| `check_syntax` | `.py` / `.json` / `.html` 的静态解析，**不执行代码** |
| `load_skill` / `read_skill_resource` | 限定在选中的 skill 目录子树内 |

路径防护不只是字符串校验：从项目根目录开始用 `dir_fd` + `O_NOFOLLOW` **逐段打开**目录，再用 `fstat` 检查类型和硬链接数，因此「校验后替换父目录」这类攻击也挡得住。

### 可选的代码执行（默认关闭）

`config.yaml` 里 `allow_exec: true` 后，额外提供 `run_script`（跑 `.py`）和 `run_tests`（`unittest discover`）。**关闭时这两个 schema 根本不下发，模型无从得知它们存在。**

开启后的约束：

- 固定 argv 列表，**不经过 shell**；路径先过工作区边界校验。
- cwd 锁定工作目录根，超时默认 30 秒，到点按**进程组**击杀，不留孤儿进程。
- 最小环境变量，`HOME` 指向一次性临时目录——你的 API key、`~/.netrc`、用户 site-packages 都不会进入子进程（有测试覆盖这一条）。
- ⚠️ **不保证网络隔离**。纯 Python 无法可移植地断网，子进程理论上能发起网络请求。**只在你信任工作目录内容时开启。**

## skill 按需加载

`skills/<目录名>/skill.md` 需要 YAML frontmatter 里的 `name` 和 `description`：

```markdown
---
name: prd-review
description: 评审需求文档（*.prd.md）的完整性与可验收性，给出逐条修改意见
---
正文写在结束标记之后，启动时不会被读取。
```

启动只扫 frontmatter（最多 16KB），把名称和描述放进系统提示词；正文要等模型显式调用 `load_skill({"name":"prd-review"})` 才读；模板和示例再由 `read_skill_resource` 按需取——路径是**相对该 skill 目录**的：

```jsonc
read_skill_resource({"name": "prd-review", "path": "examples/checklist.md"})
// 实际读到 skills/prd-review/examples/checklist.md
```

内置两个：

- **`prd-review`** —— 评审 PRD，配套 `examples/checklist.md` 检查清单（专门用来演示资源读取这条路径）。
- **`code-verify`** —— 验证阶段的做法与 `verify.md` 的结构。

新增或修改 skill 后需重启刷新索引。skill 是工作材料，不是权限授予——它无法扩展工具白名单。

## 长期记忆与历史压缩

`workspace/memory.md` 由模型自己用 `write_file` **追加**关键决策、理由和待办；启动时读入并显示「上次的记忆已载入」。是否写入取决于模型，不会自动从对话生成。

两道上限：落盘 32KB（超出时报错并提示模型合并改写，而不是静默截断），注入提示词 8KB（按 `## ` 条目边界从新往旧保留，不会把某条记忆拦腰截断）。

对话历史是另一回事——只存在于当前进程，退出即消失。每次主模型请求前按字符数粗估 token，超过 `compact_threshold` 时另发一次**不带工具**的摘要请求，替换系统消息与最近六条之间的中间段，并保证工具调用和回执成对保留。

## token 统计

主模型、工具循环和摘要请求都使用服务端流式 `usage` 的**最终快照**（部分服务端每帧返回的是累计值，逐帧相加会严重高估）。每次请求和退出时打印已知输入/输出 token；拿不到 usage 的请求明确标为「未知」，不按零计算，也不推算金额。

## 文件结构

| 文件 | 职责 | 行数 |
| --- | --- | --- |
| `agent.py` | 配置、REPL 与命令、流式模型调用、重试、记忆裁剪、错误分流 | 440 |
| `tools.py` | 路径边界、受限读写、白名单只读命令、静态语法校验、输出截断 | 275 |
| `stages.py` | 按需求名分组的阶段推导、评审门、阶段指令 | 197 |
| `exec_tools.py` | 可选的白名单子进程执行（默认关闭） | 149 |
| `skills_loader.py` | frontmatter 索引与 skill 正文/资源的按需读取 | 118 |
| `loop.py` | 带上限的模型—工具循环、结果截断与事务式提交 | 70 |
| `compaction.py` | token 粗估、摘要生成与中间历史替换 | 66 |
| `costs.py` | 服务端 usage 的逐次记账与会话汇总 | 45 |
| `errors.py` | 可读错误类型 `AgentError` | 21 |
| `prompts/system.md` | 常驻的角色、工具、证据原则与记忆准则 | — |
| `skills/` | 内置 skill（`prd-review`、`code-verify`） | — |
| `examples/todo-app/` | 真实跑出来的完整产物示例 | — |
| `test_agent.py` | v3/v4 回归：工具安全、skill 加载、工具循环、token 账本 | 24 个用例 |
| `test_sdd_loop.py` | v5 新增：截断、阶段分组、评审门、验证工具、记忆、错误分流 | 33 个用例 |

详细的功能到代码位置的映射见 [`CODEMAP.md`](CODEMAP.md)。

## 测试

```bash
python -m unittest discover -p 'test_*.py' -v   # 57 个，全部离线
ruff check .
```

**不需要 API key，也不访问网络**：全部使用临时目录、模拟模型，以及一个走 `httpx.MockTransport` 的真实 SDK 集成测试（用来核对流式 tool_calls 的分片拼接协议）。

其中五类是离线质量评测样例——提示词契约、工具描述与分派的一致性、失败后的观察与重试、缺失资料时的诚实回答、以及工作区内容无法诱导越权读取。它们检验的是**契约**，用模拟回复驱动，**不代表真实模型的任务通过率**。

## 当前边界

诚实声明，没有一条是「将来会修」的客套话：

- **执行能力有限**。默认完全不执行代码，只做静态校验；开启 `allow_exec` 后也只有 `python` 这一条路径，没有包管理、没有构建工具、没有浏览器。前端产物仍然需要人工在浏览器里验收。
- **子进程不保证网络隔离**，见上文。
- **阶段只看文件名和批准标记**，不校验工件内容的质量。文件存在、戳盖上了，不等于内容是对的——这正是评审门需要人来操作的原因。
- **没有跨进程的对话历史持久化**。只有显式追加的 `memory.md` 会在重启后载入。历史压缩和 `max_rounds` 都不是模型的硬 token 限制，极长的系统消息仍可能超出上下文上限。
- **测试不连真实服务**。57 个用例全部离线，集成测试验证的是 SDK 协议层的分片拼接（走 `httpx.MockTransport`）。它们保证的是契约，不是任何真实模型的任务通过率。
- 如果你的服务端不支持流式 tool calling，模型请求会失败。

**2026-12-28 已完成真实端到端验证**：对接真实的 OpenAI 兼容端点，流式 tool calling、多轮工具循环、skill 三层加载、工件落盘、评审门拦截与阶段推进全部跑通。README 顶部的演示 GIF 就是那次会话。
- `config.yaml` 含可用凭据，已在 `.gitignore` 中并由 CI 检查。密钥泄露时及时轮换。

## License

[MIT](LICENSE)
