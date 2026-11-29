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
- **Never weaken safety invariants.**
  - Do not allow onboarding steps to be skipped.
  - Keep `calculator.py` 100% AST-based (never use `eval()` or `exec()`).
  - Keep the Head Librarian out of application code and the Site Check strictly read-only.
  - Keep light metrics numbers-only (never log source code or personal data).
- **Test everything deterministically.** All unit tests must pass offline with no GPU, no API keys, and no network access.

## Opening a Pull Request

1. Keep PRs focused on one clear improvement.
2. Add or update tests under `tests/`.
3. Verify `uv run pytest -v` and `uv run ruff check src tests` both pass cleanly.
4. Explain what changed and why in plain language.
