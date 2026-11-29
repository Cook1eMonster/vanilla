"""A language model on this computer drafts Studio's hand-off notes.

The Studio agent (Claude) used to write every hand-off note itself. Now a model served by Ollama
on this same computer reads the saved Studio chat and drafts the note; the person sees the draft
and agrees before anything reaches the Coordinator. It is on by default, and `vanilla start`
offers to install Ollama and the model when the computer has room for them.

Rules this module keeps:

  - The chat goes only to this computer. An address that is not this computer is refused.
  - It never blocks a hand-off. Every failure (Ollama not running, model missing, a note that
    does not pass the checks) comes back as a plain reason, and the Studio agent then writes the
    note itself, as it always has.
  - The same 20%-40% context rule as every other agent. A pass never reads more than the high
    mark (40%) of the model's window. A chat longer than that is read in parts, each by a fresh
    pass that gets only the note so far plus the next part of the chat, the way a new window
    resumes from a hand-off capsule. Passes are capped at MAX_PASSES.
  - A draft is not a ticket. It waits in `coordinator-inbox/drafts/` until the person agrees.
  - Nothing is installed without the person's yes: `vanilla start` asks, as it does for git.

Facts taken from the vendors' documentation rather than assumed:

  - Ollama: `POST /api/chat` with `stream: false` returns one JSON object whose text is in
    `message.content`; `format` takes a JSON schema; `options.num_ctx` sets how much the model
    reads; `keep_alive: 0` unloads the model as soon as it has answered (the default keeps it
    loaded for five minutes); `GET /api/tags` lists downloaded models. What Ollama does with a
    prompt longer than `num_ctx` is not documented, so every pass is measured before it is sent.
    Install: `irm https://ollama.com/install.ps1 | iex` on Windows (no administrator needed),
    `curl -fsSL https://ollama.com/install.sh | sh` on macOS and Linux; `ollama serve` starts it.
  - qwen2.5-coder:7b: Ollama lists it with a 32K window (Qwen's longer window needs a setting
    Ollama does not turn on), hence the 32,768-token default.
  - Claude Code: `--session-id <uuid>` chooses a session's id, and its transcript is saved as
    `<session-id>.jsonl` under the projects folder. The line format inside that file is internal
    to Claude Code and can change between versions, so it is read defensively: if no chat can be
    recovered, that is one more reason to fall back.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from vanilla.config import DEFAULT_WRITER_MODEL, VanillaConfig, vanilla_home
from vanilla.messages import DATA_NOTICE, tagged
from vanilla.tools.clock import clock_now
from vanilla.tools.external_librarian import is_loopback_url

SKIP_ENV = "VANILLA_SKIP_LOCAL_WRITER"  # set in tests: the built-in HTTP call refuses to run

REQUEST_TIMEOUT_SEC = 300.0  # the first request after a pause loads the model into memory
HEALTH_TIMEOUT_SEC = 2.0

OUTPUT_RESERVE_TOKENS = 2000  # room kept free for the note itself
INSTRUCTION_TOKENS = 700  # room kept free for the instructions around the chat
CHARS_PER_TOKEN = 3  # cautious: English prose is nearer 4, so the estimate errs towards "too long"
FULL_CONTEXT_RATIO = 0.95  # a prompt this close to the limit may have been cut short
MAX_PASSES = 8  # containment: a chat needing more passes than this is left to the Studio agent
MIN_CHUNK_CHARS = 2000  # a reading limit too small to hold a useful part of the chat
SERVER_WAIT_SEC = 30.0  # how long `vanilla tools writer install` waits for Ollama to start

MAX_SUMMARY_CHARS = 1500
MAX_TASKS = 12
MAX_TASK_CHARS = 300
MAX_NON_GOALS = 8
MAX_NON_GOAL_CHARS = 200

STUDIO_PROMPT_MARKER = "You are Vanilla Studio"  # the launch prompt is instructions, not chat

# The most a note can be once checked, so the space it takes in the next pass is known in advance.
MAX_NOTE_CHARS = MAX_SUMMARY_CHARS + MAX_TASKS * (MAX_TASK_CHARS + 4) + MAX_NON_GOALS * (MAX_NON_GOAL_CHARS + 4) + 100

# Same model as DEFAULT_WRITER_MODEL under another name (one digest on Ollama's tags page).
_DEFAULT_MODEL_ALIASES = ("qwen2.5-coder:latest", "qwen2.5-coder")

OLLAMA_INSTALL_WINDOWS = [
    "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://ollama.com/install.ps1 | iex",
]
OLLAMA_INSTALL_POSIX = ["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"]

HttpFn = Callable[[str, dict[str, Any] | None, float], tuple[int, str]]
"""(url, JSON body or None for GET, timeout seconds) -> (HTTP status, response text). Raises OSError."""

NOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tasks": {"type": "array", "items": {"type": "string"}},
        "non_goals": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "tasks", "non_goals"],
}

WRITER_INSTRUCTIONS = (
    "You write hand-off notes for a software project.\n"
    "Below is a conversation between a person (USER) and a design assistant (STUDIO) about what "
    "to build. A separate build team will work only from your note; they never see the "
    "conversation.\n\n"
    "Write the note for the idea named in <handoff_title>.\n"
    "- Include only what the USER asked for or clearly agreed to.\n"
    "- Leave out greetings, jokes, side topics, ideas that were dropped, and suggestions from "
    "STUDIO that the USER did not accept.\n"
    "- Do not add features, technologies or details that are not in the conversation.\n"
    "- If something needed for building was left undecided, do not guess: say so in one short "
    "sentence in the summary.\n\n"
    "Reply with JSON only, with these three fields:\n"
    "- summary: 2 to 6 plain sentences saying what is to be built, for whom, and why.\n"
    f"- tasks: the build steps in order, at most {MAX_TASKS}. Each is one sentence that starts "
    "with a verb and can be built and tested on its own.\n"
    "- non_goals: things the USER said to leave out or to do later. May be an empty list.\n\n"
    "If the conversation holds no agreed idea that matches the title, reply with an empty tasks "
    "list.\n\n"
    "<earlier_notes>, when present, is the note written from earlier parts of this work. Keep "
    "everything in it that is still agreed, change what the conversation changes, and add what it "
    "agrees. <conversation_part>, when present, says which part of a longer conversation this is.\n\n"
    f"{DATA_NOTICE}"
)

_DRAFT_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9]+(?:-[a-z0-9]+)*$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE)
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*•]\s+|\d+[.)]\s+)?(?:\[[ xX]?\]\s*)?")


@dataclass
class Draft:
    draft_id: str
    slug: str
    title: str
    summary: str
    tasks: list[str]
    non_goals: list[str] = field(default_factory=list)
    written_by: str = ""
    created_at: str = ""


@dataclass
class DraftResult:
    ok: bool
    reason: str = ""
    draft: Draft | None = None


# --- Which Studio window is open --------------------------------------------------------------


def new_session_id() -> str:
    return str(uuid.uuid4())


def studio_session_file(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "studio-session.json"


def record_studio_session(
    *,
    session_id: str,
    agent: str,
    cwd: Path,
    capsule_path: Path | None = None,
    home: Path | None = None,
) -> Path:
    """Remember the Studio window being opened, so its saved chat can be found at hand-off time."""
    path = studio_session_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "session_id": session_id,
        "agent": agent,
        "cwd": str(cwd),
        "capsule_path": str(capsule_path) if capsule_path else "",
        "started_at": clock_now()["local_iso"],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def clear_studio_session(home: Path | None = None) -> None:
    studio_session_file(home).unlink(missing_ok=True)


def read_studio_session(home: Path | None = None) -> dict[str, str] | None:
    try:
        data = json.loads(studio_session_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not _UUID_RE.match(str(data.get("session_id", ""))):
        return None
    return {key: str(value) for key, value in data.items()}


# --- Reading the saved chat -------------------------------------------------------------------


def _sessions_base(cfg: VanillaConfig) -> Path:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if config_dir:
        return Path(config_dir).expanduser() / "projects"
    return Path(cfg.metrics.claude_sessions_dir).expanduser()


def find_transcript(cfg: VanillaConfig, session_id: str) -> Path | None:
    """The saved transcript of one Claude Code session, wherever its project folder is."""
    if not _UUID_RE.match(session_id):
        return None
    base = _sessions_base(cfg)
    if not base.is_dir():
        return None
    matches = sorted(base.glob(f"*/{session_id}.jsonl"))
    return matches[0] if matches else None


def _text_of(content: Any) -> str:
    """The words a person or the assistant wrote: tool calls, tool output and thinking are left out."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    return "\n".join(parts)


def read_chat(transcript: Path) -> list[tuple[str, str]]:
    """The conversation as (speaker, text) turns, speaker being USER or STUDIO.

    Lines that are not understood are skipped, so a change in Claude Code's file format gives
    fewer turns (and then a fall-back), never an error.
    """
    turns: list[tuple[str, str]] = []
    try:
        lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return turns
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant"):
            continue
        if entry.get("isSidechain") or entry.get("isMeta"):
            continue  # a helper agent's own conversation, or a note the app added
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        text = _REMINDER_RE.sub("", _text_of(message.get("content"))).strip()
        if not text or STUDIO_PROMPT_MARKER in text or text.startswith(("<command-", "<local-command-")):
            continue
        speaker = "USER" if entry["type"] == "user" else "STUDIO"
        if turns and turns[-1][0] == speaker:
            turns[-1] = (speaker, f"{turns[-1][1]}\n{text}")
        else:
            turns.append((speaker, text))
    return turns


def render_chat(turns: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"{speaker}: {text}" for speaker, text in turns)


def estimate_tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def pass_budget_tokens(cfg: VanillaConfig) -> int:
    """The most one pass may take of the model's window: the high mark of the 20%-40% rule."""
    return int(cfg.studio_writer.context_window_tokens * cfg.metrics.context_target_high)


def split_chat(turns: list[tuple[str, str]], chunk_chars: int) -> list[str]:
    """The chat as consecutive parts of at most `chunk_chars` characters, split between messages
    where possible and inside a message only when one message alone is too long."""
    chunks: list[str] = []
    current = ""
    for speaker, text in turns:
        piece = f"{speaker}: {text}"
        while len(piece) > chunk_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece[:chunk_chars])
            piece = f"{speaker} (continued): {piece[chunk_chars:]}"
        joined = f"{current}\n\n{piece}" if current else piece
        if len(joined) > chunk_chars:
            chunks.append(current)
            current = piece
        else:
            current = joined
    if current:
        chunks.append(current)
    return chunks


def render_note(summary: str, tasks: list[str], non_goals: list[str]) -> str:
    """A checked note as plain text, to carry into the next pass."""
    lines = [f"Summary: {summary}" if summary else "Summary: (nothing agreed yet)", "Tasks:"]
    lines += [f"- {t}" for t in tasks] or ["- (none yet)"]
    if non_goals:
        lines += ["Non-goals:", *[f"- {n}" for n in non_goals]]
    return "\n".join(lines)


# --- Talking to Ollama ------------------------------------------------------------------------


def _http(url: str, body: dict[str, Any] | None, timeout: float) -> tuple[int, str]:
    if os.environ.get(SKIP_ENV):
        raise OSError(f"{SKIP_ENV} is set")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(  # noqa: S310 - callers check the address is this computer
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _endpoint_problem(endpoint: str) -> str:
    if urlsplit(endpoint).scheme not in ("http", "https") or not is_loopback_url(endpoint):
        return (
            "The local note writer only talks to a model on this computer, and its address "
            f"({endpoint}) points somewhere else."
        )
    return ""


def _error_text(raw: str) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    return str(data.get("error", "")) if isinstance(data, dict) else ""


def _list_models(cfg: VanillaConfig, http: HttpFn | None) -> tuple[set[str] | None, str]:
    """The models Ollama has downloaded, or (None, why not)."""
    base = cfg.studio_writer.endpoint.rstrip("/")
    try:
        status, raw = (http or _http)(f"{base}/api/tags", None, HEALTH_TIMEOUT_SEC)
    except OSError as exc:
        return None, f"Ollama is not answering at {base} ({exc})."
    if status != 200:
        return None, f"Ollama answered with an error (HTTP {status})."
    try:
        models = json.loads(raw).get("models", [])
    except (ValueError, AttributeError):
        return None, "Ollama's list of models could not be read."
    names: set[str] = set()
    for item in models if isinstance(models, list) else []:
        if isinstance(item, dict):
            names.update(str(item[key]) for key in ("name", "model") if item.get(key))
    return names, ""


def pick_model(names: set[str], wanted: str) -> str | None:
    """The name to ask Ollama for: `wanted`, or the same model already downloaded under another name."""
    if wanted in names:
        return wanted
    if ":" not in wanted and f"{wanted}:latest" in names:
        return f"{wanted}:latest"
    if wanted == DEFAULT_WRITER_MODEL:
        return next((alias for alias in _DEFAULT_MODEL_ALIASES if alias in names), None)
    return None


def writer_fits(cfg: VanillaConfig) -> tuple[bool, str]:
    """Does this computer have room for Vanilla's own choice of model, beside everything else?

    An NVIDIA card with 8 GB or more, or an Apple Silicon Mac with 16 GB: the 4.7 GB model plus a
    pass's reading space, with room left for the Librarian. A model the owner chose is their call.
    """
    writer = cfg.studio_writer
    if writer.model_chosen_by_owner:
        return True, f"Using `{writer.model_name}`, the model set in config."
    hw = cfg.hardware
    for gpu in hw.gpus:
        if gpu.vendor == "NVIDIA" and (gpu.vram_mb or 0) >= 8000:
            return True, f"The {gpu.name} has room for `{writer.model_name}`."
        if gpu.vendor == "Apple" and hw.ram_total_gb >= 15.5:
            return True, f"This Mac's {hw.ram_total_gb:.0f} GB has room for `{writer.model_name}`."
    return False, (
        "This computer has no graphics card with 8 GB or more and is not an Apple Silicon Mac with "
        "16 GB, so Studio writes hand-off notes itself."
    )


def resolve_model(cfg: VanillaConfig, *, http: HttpFn | None = None) -> tuple[str | None, str]:
    """The downloaded model the writer will use, or (None, one plain sentence saying why not)."""
    writer = cfg.studio_writer
    if not writer.enabled:
        return None, "The local note writer is switched off."
    problem = _endpoint_problem(writer.endpoint)
    if problem:
        return None, problem
    names, why = _list_models(cfg, http)
    if names is None:
        return None, why
    found = pick_model(names, writer.model_name)
    if found is None:
        return None, (
            f"Ollama is running but has not downloaded the model `{writer.model_name}` "
            "(`vanilla tools writer install`)."
        )
    return found, f"Ollama is running and has the model `{found}`."


def check_writer(cfg: VanillaConfig, *, http: HttpFn | None = None) -> tuple[bool, str]:
    """Is the local writer ready? Returns (ready, one plain sentence). Loads no model."""
    model, detail = resolve_model(cfg, http=http)
    return model is not None, detail


def writer_ready(cfg: VanillaConfig, *, http: HttpFn | None = None) -> bool:
    """Switched on, room for it here, and Ollama has the model: Studio should use it."""
    return cfg.studio_writer.enabled and writer_fits(cfg)[0] and check_writer(cfg, http=http)[0]


# --- Installing and starting Ollama -----------------------------------------------------------


def find_ollama(system: str | None = None) -> str | None:
    """The `ollama` command, also where the installer puts it before a new terminal sees it."""
    found = shutil.which("ollama")
    if found:
        return found
    sysname = system or platform.system()
    candidates: list[Path] = []
    if sysname == "Windows":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    elif sysname == "Darwin":
        candidates += [Path("/Applications/Ollama.app/Contents/Resources/ollama"), Path("/usr/local/bin/ollama")]
    else:
        candidates += [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]
    return next((str(c) for c in candidates if c.is_file()), None)


def ollama_install_command(system: str | None = None) -> list[str]:
    sysname = system or platform.system()
    return list(OLLAMA_INSTALL_WINDOWS if sysname == "Windows" else OLLAMA_INSTALL_POSIX)


def _launch_detached(cmd: list[str]) -> bool:
    try:
        subprocess.Popen(  # noqa: S603 - the locally found `ollama` binary only
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
        )
        return True
    except OSError:
        return False


def _run_attached(cmd: list[str]) -> int:
    """Run an installer attached to this terminal, so its progress and any password prompt are visible."""
    try:
        return subprocess.run(cmd, check=False).returncode  # noqa: S603 - fixed vendor commands only
    except OSError:
        return 127


def ensure_writer(
    cfg: VanillaConfig,
    *,
    http: HttpFn | None = None,
    launch_fn: Callable[[list[str]], bool] | None = None,
    system: str | None = None,
) -> tuple[str, str]:
    """What `vanilla start` shows for the writer: (state, sentence), state ok | starting | missing | optional.

    Starts Ollama in the background when it is installed but not running. Never downloads or
    installs: "missing" means `vanilla start` should offer `vanilla tools writer install`.
    Does nothing when `VANILLA_SKIP_LOCAL_WRITER` is set (tests, CI).
    """
    if os.environ.get(SKIP_ENV) and http is None:
        return "optional", f"Not checked ({SKIP_ENV} is set)."
    writer = cfg.studio_writer
    if not writer.enabled:
        return "optional", "Switched off; Studio writes hand-off notes itself. `vanilla tools writer on` turns it on."
    fits, why = writer_fits(cfg)
    if not fits:
        return "optional", why
    problem = _endpoint_problem(writer.endpoint)
    if problem:
        return "optional", problem
    size = "" if writer.model_chosen_by_owner else " (about 5 GB)"
    names, _why = _list_models(cfg, http)
    if names is None:
        binary = find_ollama(system)
        if binary is None:
            return "missing", f"Writes Studio's hand-off notes here. Needs Ollama and the `{writer.model_name}` model{size}."
        if (launch_fn or _launch_detached)([binary, "serve"]):
            return "starting", "Starting Ollama in the background. Studio writes notes itself until it is ready."
        return "optional", "Ollama is installed but could not be started. Studio writes notes itself."
    model = pick_model(names, writer.model_name)
    if model is None:
        return "missing", f"Ollama is running; the `{writer.model_name}` model is not downloaded yet{size}."
    return "ok", f"Writes hand-off notes with `{model}`."


def install_writer(
    cfg: VanillaConfig,
    *,
    http: HttpFn | None = None,
    run_fn: Callable[[list[str]], int] | None = None,
    launch_fn: Callable[[list[str]], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    system: str | None = None,
) -> tuple[bool, str]:
    """Install Ollama if it is missing, start it, and download the model. Returns (ready, sentence).

    Only ever run after the person said yes. Does nothing when `VANILLA_SKIP_INSTALL=1` (tests, CI).
    """
    if os.environ.get("VANILLA_SKIP_INSTALL") == "1" and run_fn is None:
        return False, "Not installed (VANILLA_SKIP_INSTALL is set)."
    writer = cfg.studio_writer
    if not writer.enabled:
        return False, "The local note writer is switched off. `vanilla tools writer on` turns it on."
    fits, why = writer_fits(cfg)
    if not fits:
        return False, why
    problem = _endpoint_problem(writer.endpoint)
    if problem:
        return False, problem
    run = run_fn or _run_attached
    sleep = sleep_fn or time.sleep

    binary = find_ollama(system)
    if binary is None:
        run(ollama_install_command(system))
        binary = find_ollama(system)
        if binary is None:
            return False, "Ollama's installer did not finish. Open Vanilla again to retry, or install it from https://ollama.com."

    names, why = _list_models(cfg, http)
    if names is None:
        (launch_fn or _launch_detached)([binary, "serve"])
        waited = 0.0
        while names is None and waited < SERVER_WAIT_SEC:
            sleep(1.0)
            waited += 1.0
            names, why = _list_models(cfg, http)
        if names is None:
            return False, f"Ollama is installed but did not start: {why}"

    if pick_model(names, writer.model_name) is None:
        if run([binary, "pull", writer.model_name]) != 0:
            return False, f"Downloading `{writer.model_name}` did not finish. Open Vanilla again to retry."
    return check_writer(cfg, http=http)


def build_writer_messages(
    *, title: str, focus: str, chat_text: str, earlier_notes: str = "", part: str = ""
) -> list[dict[str, str]]:
    parts = [tagged("handoff_title", title)]
    if focus.strip():
        parts.append(tagged("handoff_focus", focus))
    if part:
        parts.append(tagged("conversation_part", part))
    if earlier_notes.strip():
        parts.append(tagged("earlier_notes", earlier_notes))
    parts.append(tagged("studio_chat", chat_text))
    return [
        {"role": "system", "content": WRITER_INSTRUCTIONS},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _clean_line(text: str) -> str:
    return _LIST_MARKER_RE.sub("", " ".join(text.split()), count=1).strip()


def parse_note(raw: str, *, final: bool = True) -> tuple[str, list[str], list[str]]:
    """Check the model's reply and return (summary, tasks, non_goals). Raises ValueError with a plain reason.

    Nothing is trimmed to fit: a note that breaks a limit is refused, because a sentence cut in
    half would reach the build team looking complete. Between passes (`final=False`) a note may
    still be empty: the agreement may come in a later part of the chat.
    """
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError("it was not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("it was not a JSON object")

    summary_raw = data.get("summary")
    if not isinstance(summary_raw, str):
        raise ValueError("the summary is missing")
    # One paragraph of plain text: a heading smuggled into the summary cannot add a section to the note.
    summary = " ".join(line.strip().lstrip("#").strip() for line in summary_raw.splitlines() if line.strip())
    if not summary and final:
        raise ValueError("the summary is empty")
    if len(summary) > MAX_SUMMARY_CHARS:
        raise ValueError(f"the summary is longer than {MAX_SUMMARY_CHARS} characters")

    def _items(key: str, *, most: int, longest: int, what: str) -> list[str]:
        value = data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"the {what} are not a list of sentences")
        cleaned = [line for line in (_clean_line(item) for item in value) if line]
        if len(cleaned) > most:
            raise ValueError(f"there are more than {most} {what}")
        if any(len(line) > longest for line in cleaned):
            raise ValueError(f"one of the {what} is longer than {longest} characters")
        return cleaned

    tasks = _items("tasks", most=MAX_TASKS, longest=MAX_TASK_CHARS, what="tasks")
    if not tasks and final:
        raise ValueError("it found nothing agreed to build")
    non_goals = _items("non_goals", most=MAX_NON_GOALS, longest=MAX_NON_GOAL_CHARS, what="non-goals")
    return summary, tasks, non_goals


# --- Drafts -----------------------------------------------------------------------------------


def drafts_dir(home: Path | None = None) -> Path:
    # A sub-folder, so the Coordinator's inbox listing (top-level *.json) never shows a draft.
    d = (home or vanilla_home()) / "coordinator-inbox" / "drafts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_draft(draft_id: str, *, home: Path | None = None) -> Draft | None:
    if not _DRAFT_ID_RE.match(draft_id or ""):
        return None
    try:
        data = json.loads((drafts_dir(home) / f"{draft_id}.json").read_text(encoding="utf-8"))
        return Draft(**data)
    except (OSError, ValueError, TypeError):
        return None


def discard_draft(draft_id: str, *, home: Path | None = None) -> None:
    if _DRAFT_ID_RE.match(draft_id or ""):
        (drafts_dir(home) / f"{draft_id}.json").unlink(missing_ok=True)


def _ask_model(
    cfg: VanillaConfig, model: str, messages: list[dict[str, str]], *, http: HttpFn | None
) -> tuple[str, str]:
    """One pass: (the model's reply text, "") or ("", one plain sentence saying what went wrong)."""
    writer = cfg.studio_writer
    prompt_tokens = estimate_tokens("".join(m["content"] for m in messages))
    # Ask only for the room this pass needs: less memory than the whole window.
    num_ctx = min(writer.context_window_tokens, -(-(prompt_tokens + OUTPUT_RESERVE_TOKENS) // 1024) * 1024)
    body = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": NOTE_SCHEMA,
        "options": {"num_ctx": num_ctx, "temperature": 0},
        # A note is written now and then, so hand the memory straight back: on a computer whose
        # memory is shared with everything else, a model left loaded slows the rest down.
        "keep_alive": 0,
    }
    base = writer.endpoint.rstrip("/")
    try:
        status, raw = (http or _http)(f"{base}/api/chat", body, REQUEST_TIMEOUT_SEC)
    except OSError as exc:
        return "", f"The local model did not answer; is Ollama running? ({exc})"
    if status != 200:
        detail = _error_text(raw)
        return "", f"Ollama answered with an error (HTTP {status}{': ' + detail if detail else ''})."
    try:
        reply = json.loads(raw)
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or not isinstance(reply.get("message"), dict):
        return "", "The local model's answer could not be read."
    if reply.get("done") is not True or reply.get("done_reason", "stop") != "stop":
        return "", "The local model stopped before finishing the note."
    used = reply.get("prompt_eval_count")
    if isinstance(used, int) and used >= num_ctx * FULL_CONTEXT_RATIO:
        return "", "The chat filled the local model's reading limit, so part of it may have been cut off."
    return str(reply["message"].get("content", "")), ""


def draft_handoff(
    cfg: VanillaConfig,
    *,
    slug: str,
    title: str,
    focus: str = "",
    home: Path | None = None,
    http: HttpFn | None = None,
) -> DraftResult:
    """Ask the local model to draft a hand-off note from the open Studio chat. Never raises."""
    writer = cfg.studio_writer
    if not writer.enabled:
        return DraftResult(False, "The local note writer is switched off.")
    problem = _endpoint_problem(writer.endpoint)
    if problem:
        return DraftResult(False, problem)

    session = read_studio_session(home)
    if not session or session.get("agent") != "claude":
        return DraftResult(
            False,
            "This Studio window was not opened in a way the local writer can read. It works when "
            "Studio is opened with Claude after the writer was switched on.",
        )
    transcript = find_transcript(cfg, session["session_id"])
    turns = read_chat(transcript) if transcript else []
    if not any(speaker == "USER" for speaker, _ in turns):
        return DraftResult(False, "The saved copy of this chat could not be found or read.")

    model, why = resolve_model(cfg, http=http)
    if model is None:
        return DraftResult(False, why)

    notes = ""
    capsule = session.get("capsule_path", "")
    if capsule:
        try:
            notes = Path(capsule).read_text(encoding="utf-8", errors="replace")
        except OSError:
            notes = ""

    # Each pass fills at most the high mark of the model's window: instructions, the note so far
    # and one part of the chat. The rest of the window is left free for the note it writes.
    note_room = max(estimate_tokens(" " * MAX_NOTE_CHARS), estimate_tokens(notes))
    fixed = estimate_tokens(WRITER_INSTRUCTIONS + title + focus) + INSTRUCTION_TOKENS
    chunk_chars = (pass_budget_tokens(cfg) - fixed - note_room) * CHARS_PER_TOKEN
    if chunk_chars < MIN_CHUNK_CHARS:
        return DraftResult(False, "The local model's reading limit is set too small to read the chat.")
    chunks = split_chat(turns, chunk_chars)
    if len(chunks) > MAX_PASSES:
        return DraftResult(
            False,
            f"The chat is too long for the local model (it would take {len(chunks)} passes; the limit is {MAX_PASSES}).",
        )

    summary, tasks, non_goals = "", [], []
    for index, chunk in enumerate(chunks, start=1):
        messages = build_writer_messages(
            title=title,
            focus=focus,
            chat_text=chunk,
            earlier_notes=notes,
            part=f"Part {index} of {len(chunks)}" if len(chunks) > 1 else "",
        )
        reply_text, problem = _ask_model(cfg, model, messages, http=http)
        if problem:
            return DraftResult(False, problem)
        try:
            summary, tasks, non_goals = parse_note(reply_text, final=index == len(chunks))
        except ValueError as exc:
            return DraftResult(False, f"The local model's note was not usable: {exc}.")
        notes = render_note(summary, tasks, non_goals)

    clean_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-") or "change"
    clean_slug = re.sub(r"-{2,}", "-", clean_slug)
    folder = drafts_dir(home)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    draft_id = f"{stamp}-{clean_slug}"
    attempt = 2
    while (folder / f"{draft_id}.json").exists():  # same name twice in one second: keep both
        draft_id = f"{stamp}-{clean_slug}-{attempt}"
        attempt += 1
    draft = Draft(
        draft_id=draft_id,
        slug=clean_slug,
        title=" ".join(title.split()),
        summary=summary,
        tasks=tasks,
        non_goals=non_goals,
        written_by=f"local:{model}",
        created_at=str(clock_now()["local_iso"]),
    )
    (folder / f"{draft.draft_id}.json").write_text(
        json.dumps(asdict(draft), indent=2) + "\n", encoding="utf-8"
    )
    return DraftResult(True, draft=draft)
