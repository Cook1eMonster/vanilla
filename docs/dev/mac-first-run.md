# First run on an Apple Silicon Mac: hand-off

This file is a prompt. On the Mac, open Claude Code in the Vanilla folder and say:

> Read `docs/dev/mac-first-run.md` and carry it out.

Everything below is addressed to that session.

---

## Your job

You are on an Apple Silicon Mac (16 GB of shared memory). Vanilla and its companion GPU Librarian (`librarian-mcp`) have just gained Mac support, written and tested on a Windows laptop with no Apple GPU. **None of the Mac-specific behaviour has ever run on a Mac.** Run it for real, fix what breaks, and record what you measured.

Work through the steps in order. Stop at the first thing that fails, find the cause, fix it, re-run that step, then continue. Prefer the real error over a guess: every log path you need is listed below.

Done means: a person can double-click the Desktop shortcut, the Librarian starts by itself, a search is answered by the GPU Librarian, and the same search still gets an answer after the Librarian is stopped.

## Background you need

- Vanilla is a Python CLI (`vanilla`) that wraps the Claude Code and Gemini CLIs. Read `README.md` and `ARCHITECTURE.md` first; the new modules are `launcher.py`, `updater.py`, `managed_librarian.py`, `tools/external_librarian.py` and `system_check.py`.
- The built-in Librarian is keyword search (`tools/librarian.py`). The GPU Librarian is a separate project, `librarian-mcp`: BGE-M3 embeddings plus the `bge-reranker-v2-m3` reranker, served over HTTP on `http://127.0.0.1:8765/mcp`.
- `vanilla tools librarian install` clones `librarian-mcp` into `~/.vanilla/managed-librarian/librarian-mcp`, runs `uv sync` there, writes `~/.vanilla/managed-librarian/repos.yaml` for this computer, and starts the server in the background. `vanilla start` (what the Desktop shortcut runs) starts it again on every launch.
- In `external` mode Vanilla's own Librarian tools forward to that server and fall back to keyword search whenever it does not answer. `vanilla tools librarian` says which one is answering and why.
- `librarian-mcp` is a **private** repository, the sibling of the one Vanilla was cloned from. This Mac's GitHub login (`gh auth status`) must be able to read it.

## Getting Vanilla onto the Mac

If Vanilla is not on this Mac yet, the owner runs the one-step installer in Terminal first, then opens Claude Code in `~/vanilla`:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/Cook1eMonster/vanilla/main/install.sh)
```

Add `--dev` to the end of that line on a computer used to work on Vanilla itself (see "Developer mode" below).

It checks for git, uv, Claude Code and `gh`, installs what is missing after a yes, clones Vanilla and creates the Desktop shortcut. **This script has never installed anything on a real Mac either**: only its syntax and its report-only mode are exercised, by the test suite on GitHub's macOS and Linux machines. If it fails, that is the first thing to fix (`install.sh` in the repository root; `--check` reports without changing anything).

## Developer mode

When `vanilla start` fails, the Desktop shortcut says so and keeps its window open. In developer mode it also asks "Open Claude to look at it?" and, on yes, starts Claude in the Vanilla folder with a prompt that points at this file; when that session ends, it tries to start Vanilla again. The offer is part of the shortcut script itself, so it works even when Vanilla cannot run.

- Turn it on: `uv run vanilla shortcut --dev`, or install with `--dev`, or simply create the empty file `~/.vanilla/dev-mode`.
- Turn it off: `uv run vanilla shortcut --no-dev`, or delete that file.
- A shortcut created before this feature existed does not have the offer: run `uv run vanilla shortcut` once to recreate it.

It is off by default, and should stay off on the computers of people who only use Vanilla: a fix made in place leaves the copy with local changes, and `vanilla update` then refuses to update it until they are published or undone. If you arrived here through that offer, the failing command is `uv run vanilla start`; work on a new branch as the rules below say.

## Before you start, check

1. The file `src/vanilla/managed_librarian.py` exists in the Vanilla folder. If it does not, this copy predates the work (it was probably cloned from `main` before the pull request was merged): ask the owner which branch to use.
2. After step 4 below, `grep -n pick_device ~/.vanilla/managed-librarian/librarian-mcp/src/librarian/engine.py` finds a match. If it does not, the Librarian's Apple Silicon change is not on its `main` yet, and `uv sync` will fail on a Mac for that reason alone. Say so and stop; do not work around it.

## Steps

1. **Tests.** `uv sync`, then `uv run pytest -q` and `uv run ruff check src tests`. These already pass on GitHub's macOS runners, so a failure here is about this machine.
2. **Onboarding.** `uv run vanilla onboard`. Note which Librarian profile the hardware benchmark picks; `hybrid-gpu-full` is expected on 16 GB. If onboarding offers to install PyTorch into Vanilla's own environment, decline: nothing in Vanilla uses it.
3. **Shortcut and launcher.** `uv run vanilla shortcut`, then double-click `Vanilla.command` on the Desktop. Check that a terminal opens, the update check runs, Docker is started if it is installed, the cockpit appears, and a prompt is left open where `vanilla` works.
4. **Install the Librarian.** `uv run vanilla tools librarian install`. Watch for: the clone (private repository), `uv sync` on macOS arm64 (PyTorch must come from PyPI, not the CUDA index), and the server start.
5. **Is it up?** `curl -s http://127.0.0.1:8765/health`. If nothing answers, read `~/.vanilla/managed-librarian/server.log`.
6. **First index.** Open Vanilla again so the first index starts, or run it directly:
   `uv run --project ~/.vanilla/managed-librarian/librarian-mcp librarian --config ~/.vanilla/managed-librarian/repos.yaml refresh`
   The first run downloads the two models from Hugging Face (several GB) and loads them on the Apple GPU.
7. **A real search.** `uv run vanilla tools librarian` should report the GPU Librarian. Then ask the running server directly, the same way Vanilla's bridge does, and judge whether the top results are right. The collection name is the key under `repos:` in `~/.vanilla/managed-librarian/repos.yaml`.
   ```bash
   curl -s http://127.0.0.1:8765/mcp \
     -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_code","arguments":{"query":"<a question about the project>","repo":"<collection name>"}}}'
   ```
   Do not use `librarian ... search` for this: it loads its own second copy of the models instead of using the server's, which on 16 GB is exactly the memory pressure you are trying to measure.
8. **Fallback.** Stop the server (`lsof -ti :8765 | xargs kill`), run `uv run vanilla tools librarian` again, and confirm it reports keyword search with the reason. Then open Vanilla once more and confirm the server comes back.
9. **Update.** `uv run vanilla update --check` against real GitHub.

## What was assumed and may be wrong

Check these first when something misbehaves.

- **Precision.** On the Apple GPU the models run in full precision (`_kwargs` in the Librarian's `engine.py`). This was chosen as the safe default, not measured. It roughly doubles memory compared with the 2.9 GB measured on an NVIDIA card in half precision.
- **Model loading on `mps`.** `SentenceTransformer(..., device="mps")` and `CrossEncoder(..., device="mps")` have not been exercised by this code.
- **PyTorch source.** `uv.lock` in the Librarian locks `torch 2.7.1` from PyPI for macOS. Not installed anywhere yet.
- **Background start.** `managed_librarian._launch_detached` uses `start_new_session=True`. Confirm the server survives the terminal closing.
- **"Indexed" detection.** Vanilla treats the project as indexed when `~/.vanilla/managed-librarian/data/<collection>/index.db` exists.
- **Config changes.** When `repos.yaml` changes, the running server does not reload it. Vanilla only tells the person to restart it.
- **Fallback detection.** The bridge recognises "not indexed" from the sentence the server returns (`_NOT_SERVED_MARKERS` in `tools/external_librarian.py`).
- **First install.** On a Mac without Apple's Command Line Tools, `install.sh` opens Apple's install window and stops, expecting to be run again afterwards. Without Homebrew it offers to install it (default no), and skips `gh` if declined; without `gh` signed in, the private Librarian cannot be cloned.
- **Installing from `vanilla start`.** When git or an AI assistant is missing, `vanilla start` offers to install it (`launcher.install_command`). Untested on a Mac.
- **Docker.** `open -g -a Docker` is untested. On 16 GB, Docker plus the models plus a build lane may be too much; measure it.

## Measure and write down

Add a dated "Results" section at the bottom of this file with: macOS and Python versions, how long `uv sync` took for the Librarian, the size of the model download, memory the Librarian holds once loaded (the `engine` block of `curl -s http://127.0.0.1:8765/health` after a search, and Activity Monitor), time for the first index, search latency, and whether results looked right. If you have time, run the Librarian's `scripts/benchmark.py` and compare with its `docs/benchmark.md`.

## Rules

- **Two repositories, two pull requests.** A fix in Vanilla goes on a new branch and a pull request in Vanilla; a fix in the Librarian goes on a branch and a pull request in `librarian-mcp` (work in `~/.vanilla/managed-librarian/librarian-mcp`, or a separate clone). Never push to `main` in either.
- **Vanilla is public and the Librarian is private.** Do not copy anything from the Librarian's repository into Vanilla: no configuration, no project names, no addresses.
- **Keep it simple and safe by default.** The people who will use this are novices. A fix that adds a command or a setting needs a good reason; a risky option must be off unless someone turns it on.
- **Tests must not touch the real machine.** `tests/conftest.py` sets `VANILLA_SKIP_DOCKER`, `VANILLA_SKIP_INSTALL` and `VANILLA_SKIP_EXTERNAL_LIBRARIAN` for every test; anything new that starts a process or installs software must honour a flag like these, and be stubbed in its tests.
- **Report honestly.** If a step could not be verified, say so in the Results section.

## Undo

- Stop the server: `lsof -ti :8765 | xargs kill`.
- Go back to keyword search: `uv run vanilla tools librarian builtin`.
- Remove the Librarian entirely: delete `~/.vanilla/managed-librarian`.
