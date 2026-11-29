# Contributing to Vanilla

Thanks for helping improve **Vanilla**!

## Development Setup

```bash
git clone https://github.com/Cook1eMonster/vanilla.git
cd vanilla
uv sync
```

Run tests and linter:

```bash
uv run pytest -v
uv run ruff check src tests
```

## Design Principles

- **Keep it portable.** Never hardcode OS-specific paths, personal usernames, or private repo URLs. Always respect `$VANILLA_HOME`.
- **Keep Claude Code and Gemini CLI first-class.** Every harness feature (lanes, coordinator, weekly routines, MCP tools, generated instructions) should work cleanly with both CLIs.
- **Never weaken safety & containment invariants.**
  - Do not allow onboarding steps to be skipped (all 12 steps enforced).
  - Keep `MAX_CEO_RETOURS = 2` and hardcoded specialist self-audit conclusions enforced in Python code.
  - Keep `calculator.py` 100% AST-based (never use `eval()` or `exec()`).
  - Keep the Head Librarian out of application code, and the CEO & Site Check strictly read-only.
  - Keep light metrics and accounting numbers-only (never log source code or personal data).
- **Moderate FP & Pragmatic DDD.** Name modules after domain concepts, prefer small pure functions for calculations and rules, avoid unnecessary ceremony.
- **Test everything deterministically.** All unit tests must pass offline with no GPU, no API keys, and no network access.

## Opening a Pull Request

1. Keep PRs focused on one clear improvement (and keep OpenSpec specs in sync for behavior changes).
2. Run **Code Simplification** on your pending diff (behavior identical), then **Code Review** (fix every validated finding) before pushing.
3. Add or update tests under `tests/`.
4. Verify `uv run pytest -v` and `uv run ruff check src tests` both pass cleanly.
5. Explain what changed and why in plain language.
