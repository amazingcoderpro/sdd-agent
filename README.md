# sdd-agent

[![CI](https://github.com/amazingcoderpro/sdd-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/amazingcoderpro/sdd-agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**A coding agent small enough to read in one sitting — 1,400 lines, no framework, two dependencies.**

Most "build your own agent" repos stop at a `while` loop around `chat.completions`. This one keeps going to the parts that actually bite: a filesystem sandbox that survives symlink and TOCTOU attacks, a tool loop that rolls back cleanly on failure, context that can't silently blow up, and a human approval gate the agent is not allowed to open itself.

It drives one feature through six stages — **requirements → prototype → architecture → plan → code → verification** — where every stage's output is a real file on disk. The stage machine has no state variable: it re-derives the current stage by scanning the working directory each turn.

![sdd-agent demo](docs/demo.gif)

> That recording is a real session, not a mock-up: real model calls, real tool dispatch, real file written, real approval gate. [`scripts/record-demo.py`](scripts/record-demo.py) reproduces it.

📖 [中文文档](README.zh-CN.md)

## Why you might care

| If you are… | What's here |
|---|---|
| **Learning how agents work** | 9 modules, 1,381 lines, readable top to bottom. No DI container, no plugin registry, no abstraction you have to unwind first. |
| **Writing tools for an LLM** | A filesystem boundary that actually holds: `dir_fd` + `O_NOFOLLOW` opened segment by segment from the project root, `fstat` hardlink checks, no `shell=True` anywhere. Most toy agents do `path.startswith(root)` and call it a day. |
| **Fighting context blowups** | Every failure mode we hit is fixed *and documented*: tool output truncation, memory caps on both write and injection, compaction that keeps tool-call pairs intact. |
| **Into spec-driven development** | Artifacts drive the stage machine; an approval marker in the file is what releases the next stage. The agent can review its own PRD but cannot approve it. |

## Quick start

```bash
git clone https://github.com/amazingcoderpro/sdd-agent.git
cd sdd-agent

python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

cp config.example.yaml config.yaml   # fill in base_url / api_key / model
python agent.py
```

Python 3.11+. Any OpenAI-compatible Chat Completions endpoint works, as long as it supports **streaming tool calls**.

| Command | What it does |
|---|---|
| `/approve` | Approve the current stage's artifact and release the next stage |
| `/stage <name>` | Override stage detection for this session |
| `/stage auto` | Back to deriving the stage from disk |
| `/help` · `exit` | Help · quit with a token summary |

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/main-flow-dark.svg">
  <img alt="sdd-agent main flow: boot, stage detection, model-tool loop, artifact write-back" src="docs/main-flow.svg">
</picture>

The edge along the bottom is the whole idea: **tools write artifacts, and those artifacts decide the next turn's stage.** There is no workflow state variable to get out of sync — delete a file and the stage walks backwards.

<details>
<summary><b>Step-by-step walkthrough (animated)</b></summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/main-flow-story-dark.svg">
  <img alt="Animated walkthrough of the sdd-agent main flow" src="docs/main-flow-story.svg">
</picture>

</details>

Prefer clicking around? [`docs/main-flow.html`](docs/main-flow.html) is a self-contained interactive viewer — click any node to jump to the source line that backs it. GitHub shows `.html` as source, so open it via [htmlpreview](https://htmlpreview.github.io/?https://raw.githubusercontent.com/amazingcoderpro/sdd-agent/main/docs/main-flow.html) or clone and open locally.

## The parts worth stealing

**Filesystem boundary** (`tools.py`) — Path validation alone loses to a symlink swapped in after the check. Instead the agent opens the workspace path *segment by segment* from a trusted root with `O_NOFOLLOW` directory handles, then `fstat`s the final file to reject hardlinks and non-regular files. Covered by tests that actually perform the attacks.

**Transactional tool loop** (`loop.py`) — Conversation history advances on a local copy and is committed in one shot only when the model answers or the round limit trips. Any exception mid-turn rolls the whole turn back; you never end up with half a tool exchange in history.

**Context that can't silently explode** (`tools.py`, `agent.py`, `compaction.py`) — Tool results are truncated to 4,000 chars before entering history, because compaction preserves the most recent messages verbatim and therefore cannot save you from one 1 MB read. Long-term memory is capped twice: 32 KB on disk, 8 KB when injected into the system prompt — trimmed on entry boundaries so a memory is never cut in half.

**Opt-in execution** (`exec_tools.py`) — Code execution is off by default, and when off the tool schemas are never sent, so the model doesn't know they exist. Turned on, subprocesses get fixed argv (no shell), a locked cwd, a timeout enforced by process-group kill, and a minimal environment — your API key provably never reaches the child (there's a test for that).

**Three-layer skills** (`skills_loader.py`) — Startup reads only each skill's YAML frontmatter into the prompt. The body loads when the model calls `load_skill`; templates load only when it calls `read_skill_resource`. You can watch all three layers fire in the demo GIF above.

## Tests

```bash
python -m unittest discover -p 'test_*.py' -v   # 57 tests, all offline
ruff check .
```

**No API key, no network.** Temp directories, mock models, plus one integration test that drives the real SDK over `httpx.MockTransport` to verify streaming `tool_calls` fragment reassembly.

Five of them are offline quality-evaluation cases: prompt contract, tool-description/dispatch consistency, failure-then-retry observation, honest answers when source material is missing, and workspace content failing to coax the agent out of bounds. They check **contracts**, driven by scripted replies — they say nothing about any real model's task success rate.

## What it does not do

No marketing in this section.

- **Execution is deliberately limited.** Off by default; even on, it's `python` and nothing else. No package manager, no build tools, no browser. Front-end output still needs a human to open it.
- **Subprocesses are not network-isolated.** Pure Python can't portably cut off a child's network. cwd, timeout, minimal env and no-shell are real; network isolation is not claimed.
- **Stage detection reads filenames and approval markers, not quality.** A file existing and stamped doesn't mean its contents are right — that's exactly why the approval gate needs a human.
- **No cross-process conversation history.** Only the explicitly appended `memory.md` survives a restart. Compaction and `max_rounds` are not hard token limits.
- `config.yaml` holds a live credential. It's gitignored and CI fails the build if it ever lands in the tree.

**Verified end-to-end on 2026-12-28** against a real OpenAI-compatible endpoint: streaming tool calls, multi-round tool loop, skill loading, artifact write, approval gate and stage advance all work against a live model. The demo GIF is that session.

## Example output

[`examples/todo-app/`](examples/todo-app/) is a complete artifact set a real session produced — PRD with 20 testable acceptance criteria, an openable HTML prototype, architecture, plan, and a working single-file implementation. It stops at the verification stage, and [its README explains why we didn't fabricate a verification record](examples/todo-app/README.md).

## License

[MIT](LICENSE)
