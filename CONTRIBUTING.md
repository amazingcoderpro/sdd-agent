# Contributing

Thanks for looking. This is a teaching repo first — the goal is that someone can read the whole thing in one sitting and come away understanding how an agent actually works. That goal shapes what gets merged.

## Before you open a PR

```bash
python -m unittest discover -p 'test_*.py' -v   # must stay green, no API key needed
ruff check .
```

Both run in CI on Python 3.11, 3.12 and 3.13.

## What gets merged easily

- **Bug fixes with a failing test first.** If you found it, you can probably reproduce it offline.
- **Making an existing mechanism clearer** without adding surface area.
- **Security boundary hardening**, with a test that performs the attack.
- **Doc fixes.** Especially if you found a claim that the code doesn't actually back.

## What needs a conversation first

Open an issue before writing code if your change:

- **adds a dependency** — the two we have (`openai`, `PyYAML`) are the budget;
- **adds abstraction** — a registry, a plugin system, a base class with one subclass. Readability is the product here, and indirection is the main way it gets lost;
- **adds a tool** — every tool is attack surface. Bring the boundary argument, not just the feature;
- **grows a module a lot.** The whole agent is ~1,400 lines; that's a feature.

## House rules

**Claims need evidence.** The README documents what this project *can't* do, on purpose. If your change makes something work, say exactly what you verified and how. If you didn't verify it, say that instead — "should work" isn't a test result. This applies to PR descriptions as much as to the agent's own output.

**Keep the changelog rows.** Each module's docstring carries a `@changelog` table tying versions to the requirement and technique behind them. Add a row rather than rewriting history.

**Comments explain why, not what.** The code says what it does. A comment earns its place by explaining a constraint that isn't visible — why the retry only wraps connection setup, why memory has two separate caps.

**Chinese or English are both fine** in issues, PRs and comments. The codebase is bilingual already.

## Reporting a security issue

Boundary bugs in `tools.py` or `exec_tools.py` — path escapes, link-following, anything that reaches outside the workspace — open an issue with reproduction steps. This is a demo project with no production users, so there's no embargo process; a public issue is the fastest path to a fix.
