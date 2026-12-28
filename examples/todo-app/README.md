# 示例：待办清单程序

这是 sdd-site-agent **真实跑出来的产物**，不是手写的样板。整个目录就是一次会话结束后 `workspace/` 的样子。

## 目录内容

| 文件 | 阶段 | 说明 |
| --- | --- | --- |
| `待办清单程序.prd.md` | 需求 | 20 条可判定的验收标准 |
| `待办清单程序.design.html` | 原型 | 可直接用浏览器打开的交互原型 |
| `待办清单程序.arch.md` | 架构 | 四层分离、数据模型、存储 key 的取舍 |
| `待办清单程序.plan.md` | 实现规划 | T1–T10 任务、依赖顺序与验收方式 |
| `src/todo/index.html` | 编码 | 单文件零依赖实现，可直接双击打开 |
| `memory.md` | 全程 | Agent 自己追加的长期记忆，记录了每个阶段的决策与待办 |

四份文档都带 `<!-- status: approved -->` 标记——这是 v5 评审门留下的痕迹，表示当时人工批准过才放行到下一阶段。

## 它停在验证阶段

这份示例产自 v4，当时 Agent **没有执行或验证代码的能力**。`memory.md` 里 Agent 自己如实写下了这一点：

> 验证限制：当前工具仅支持只读 ls/python-version 与文件读写，无法浏览器实测；采用 read_file 静态核对 PRD 20 项验收标准。

所以这里没有 `待办清单程序.verify.md`。按 v5 的六阶段判定，这个工作区会停在**验证阶段**，而不是「全链路完成」——这正是 v5 新增验证阶段要补的那一步。我们没有补写一份验证记录：那样做等于伪造验证证据，恰恰是这个项目反复强调不能做的事。

想看完整的验证闭环，把这个目录复制成 `workspace/`，在 `config.yaml` 里设置 `allow_exec: true`，然后让 Agent 走完验证阶段。

## 试一试

```bash
# 直接看产物
open examples/todo-app/src/todo/index.html

# 或者作为起点继续跑
cp -r examples/todo-app workspace
python agent.py
```
