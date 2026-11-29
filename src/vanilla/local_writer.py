"""Optional: a language model on this computer drafts Studio's hand-off notes.

Normally the Studio agent (Claude or Gemini) writes the hand-off note itself. With
`studio_writer.model` set, a model served by Ollama on this same computer reads the saved Studio
chat and drafts the note instead; the person sees the draft and agrees before anything reaches
the Coordinator.

Rules this module keeps:

  - Off by default, and nothing here runs unless the owner sets a model name.
  - The chat goes only to this computer. An address that is not this computer is refused.
  - It never blocks a hand-off. Every failure (Ollama not running, model missing, chat too long,
    a note that does not pass the checks) comes back as a plain reason, and the Studio agent then
    writes the note itself, exactly as it does with this turned off.
  - A draft is not a ticket. It waits in `coordinator-inbox/drafts/` until the person agrees.

Facts taken from the vendors' documentation rather than assumed:

  - Ollama: `POST /api/chat` with `stream: false` returns one JSON object whose text is in
    `message.content`; `format` takes a JSON schema; `options.num_ctx` sets how much the model
    reads; `keep_alive: 0` unloads the model as soon as it has answered (the default keeps it
    loaded for five minutes); `GET /api/tags` lists downloaded models. What Ollama does with a
    prompt longer than `num_ctx` is not documented, so the chat is measured before it is sent
    and refused when it might not fit.
  - Claude Code: `--session-id <uuid>` chooses a session's id, and its transcript is saved as
    `<session-id>.jsonl` under the projects folder. The line format inside that file is internal
    to Claude Code and can change between versions, so it is read defensively: if no chat can be
    recovered, that is one more reason to fall back.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from vanilla.config import VanillaConfig, vanilla_home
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

MAX_SUMMARY_CHARS = 1500
MAX_TASKS = 12
MAX_TASK_CHARS = 300
MAX_NON_GOALS = 8
MAX_NON_GOAL_CHARS = 200

STUDIO_PROMPT_MARKER = "You are Vanilla Studio"  # the launch prompt is instructions, not chat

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


def chat_budget_chars(context_tokens: int) -> int:
    """How many characters of chat (and earlier notes) fit, leaving room for instructions and the note."""
    return max(0, context_tokens - OUTPUT_RESERVE_TOKENS - INSTRUCTION_TOKENS) * CHARS_PER_TOKEN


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


def check_writer(cfg: VanillaConfig, *, http: HttpFn | None = None) -> tuple[bool, str]:
    """Is the local writer ready? Returns (ready, one plain sentence). Loads no model."""
    writer = cfg.studio_writer
    if not writer.enabled:
        return False, "The local note writer is switched off."
    problem = _endpoint_problem(writer.endpoint)
    if problem:
        return False, problem
    base = writer.endpoint.rstrip("/")
    try:
        status, raw = (http or _http)(f"{base}/api/tags", None, HEALTH_TIMEOUT_SEC)
    except OSError as exc:
        return False, f"Ollama is not answering at {base} ({exc})."
    if status != 200:
        return False, f"Ollama answered with an error (HTTP {status})."
    try:
        models = json.loads(raw).get("models", [])
    except (ValueError, AttributeError):
        return False, "Ollama's list of models could not be read."
    names: set[str] = set()
    for item in models if isinstance(models, list) else []:
        if isinstance(item, dict):
            names.update(str(item[key]) for key in ("name", "model") if item.get(key))
    wanted = writer.model.strip()
    if wanted in names or (":" not in wanted and f"{wanted}:latest" in names):
        return True, f"Ollama is running and has the model `{wanted}`."
    return False, f"Ollama is running but has not downloaded the model `{wanted}` (`ollama pull {wanted}`)."


def build_writer_messages(
    *, title: str, focus: str, chat_text: str, earlier_notes: str = ""
) -> list[dict[str, str]]:
    parts = [tagged("handoff_title", title)]
    if focus.strip():
        parts.append(tagged("handoff_focus", focus))
    if earlier_notes.strip():
        parts.append(tagged("earlier_notes", earlier_notes))
    parts.append(tagged("studio_chat", chat_text))
    return [
        {"role": "system", "content": WRITER_INSTRUCTIONS},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _clean_line(text: str) -> str:
    return _LIST_MARKER_RE.sub("", " ".join(text.split()), count=1).strip()


def parse_note(raw: str) -> tuple[str, list[str], list[str]]:
    """Check the model's reply and return (summary, tasks, non_goals). Raises ValueError with a plain reason.

    Nothing is trimmed to fit: a note that breaks a limit is refused, because a sentence cut in
    half would reach the build team looking complete.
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
    if not summary:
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
    if not tasks:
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

    earlier_notes = ""
    capsule = session.get("capsule_path", "")
    if capsule:
        try:
            earlier_notes = Path(capsule).read_text(encoding="utf-8", errors="replace")
        except OSError:
            earlier_notes = ""

    chat_text = render_chat(turns)
    budget = chat_budget_chars(writer.context_tokens)
    size = len(chat_text) + len(earlier_notes)
    if size > budget:
        return DraftResult(
            False,
            f"The chat is too long for the local model to read in one go (about {size:,} characters; "
            f"it is set to take {budget:,}).",
        )

    body = {
        "model": writer.model.strip(),
        "messages": build_writer_messages(
            title=title, focus=focus, chat_text=chat_text, earlier_notes=earlier_notes
        ),
        "stream": False,
        "format": NOTE_SCHEMA,
        "options": {"num_ctx": writer.context_tokens, "temperature": 0},
        # A note is written now and then, so hand the memory straight back: on a computer whose
        # memory is shared with everything else, a model left loaded slows the rest down.
        "keep_alive": 0,
    }
    base = writer.endpoint.rstrip("/")
    try:
        status, raw = (http or _http)(f"{base}/api/chat", body, REQUEST_TIMEOUT_SEC)
    except OSError as exc:
        return DraftResult(False, f"The local model did not answer; is Ollama running? ({exc})")
    if status != 200:
        detail = _error_text(raw)
        return DraftResult(False, f"Ollama answered with an error (HTTP {status}{': ' + detail if detail else ''}).")
    try:
        reply = json.loads(raw)
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or not isinstance(reply.get("message"), dict):
        return DraftResult(False, "The local model's answer could not be read.")
    if reply.get("done") is not True or reply.get("done_reason", "stop") != "stop":
        return DraftResult(False, "The local model stopped before finishing the note.")
    prompt_tokens = reply.get("prompt_eval_count")
    if isinstance(prompt_tokens, int) and prompt_tokens >= writer.context_tokens * FULL_CONTEXT_RATIO:
        return DraftResult(False, "The chat filled the local model's reading limit, so part of it may have been cut off.")

    try:
        summary, tasks, non_goals = parse_note(str(reply["message"].get("content", "")))
    except ValueError as exc:
        return DraftResult(False, f"The local model's note was not usable: {exc}.")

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
        written_by=f"local:{writer.model.strip()}",
        created_at=str(clock_now()["local_iso"]),
    )
    (folder / f"{draft.draft_id}.json").write_text(
        json.dumps(asdict(draft), indent=2) + "\n", encoding="utf-8"
    )
    return DraftResult(True, draft=draft)
