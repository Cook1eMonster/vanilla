"""Base protocol and shared execution helpers for AI CLI backends (Claude Code & Gemini CLI)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from vanilla.config import AgentName
from vanilla.messages import extract_blocks, one_line, unclosed_tail

RATE_LIMIT_RE = re.compile(
    r"usage limit|rate limit|too many requests|resource_exhausted|quota exceeded|\b429\b",
    re.IGNORECASE,
)
CHAIN_STOP_RE = re.compile(r"^\W*CHAIN-STOP:\s*(.+)$", re.MULTILINE)


class RunMode(StrEnum):
    HEADLESS = "headless"
    INTERACTIVE = "interactive"
    READ_ONLY = "read_only"


@dataclass
class AgentRunRequest:
    prompt: str
    cwd: Path
    mode: RunMode = RunMode.HEADLESS
    model: str = ""
    effort: str = ""
    session_name: str = ""
    session_id: str = ""  # a UUID the launcher chose, so it can find this session's saved transcript later
    mcp_config_path: Path | None = None
    allowed_write_file: str = ""
    remote_control: bool = False
    timeout_sec: int = 3600
    env_overrides: dict[str, str] = field(default_factory=dict)
    log_file: Path | None = None


@dataclass
class AgentRunResult:
    agent: AgentName
    command: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_sec: float
    timed_out: bool = False
    rate_limited: bool = False
    stop_question: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


STOP_TAG = "chain_stop"
MAX_STOP_QUESTION_CHARS = 600
STOP_INSTRUCTION = (
    "If you need a human decision, stop immediately and end your reply with "
    f"<{STOP_TAG}>your question</{STOP_TAG}>."
)
CUT_OFF_STOP = "The agent asked for a decision, but its question was empty or cut off. Read the log before continuing."
# The example text from STOP_INSTRUCTION: an agent quoting its own instructions is not asking anything.
_STOP_PLACEHOLDERS = {"your question", "<question>", "question"}


def extract_chain_stop(text: str) -> str | None:
    """The question an agent stopped to ask, or None when it did not stop.

    The agent writes `<chain_stop>question</chain_stop>`. The older `CHAIN-STOP: question` line
    is still understood. When the tag is present but empty or cut off, the answer is still
    "stopped": pausing for a person is the safe reading of a malformed request for one.
    """
    blocks = extract_blocks(text or "", STOP_TAG)
    real = [b for b in blocks if b.body.strip().lower() not in _STOP_PLACEHOLDERS]
    for block in reversed(real):
        if block.body.strip():
            return one_line(block.body, MAX_STOP_QUESTION_CHARS)
    if real:
        return CUT_OFF_STOP  # the tag is there, with nothing inside it

    tail = unclosed_tail(text or "", STOP_TAG)
    if tail is not None:
        return one_line(tail, MAX_STOP_QUESTION_CHARS) or CUT_OFF_STOP

    legacy = [m.strip() for m in CHAIN_STOP_RE.findall(text or "")]
    legacy = [m for m in legacy if m.lower() not in _STOP_PLACEHOLDERS]
    return one_line(legacy[-1], MAX_STOP_QUESTION_CHARS) if legacy else None


def detect_rate_limit(text: str) -> bool:
    return bool(RATE_LIMIT_RE.search(text or ""))


class AgentBackend(ABC):
    name: AgentName
    binary_name: str

    def candidate_paths(self) -> list[Path]:
        return []

    def find_binary(self) -> str | None:
        found = shutil.which(self.binary_name)
        if found:
            return found
        for cand in self.candidate_paths():
            if cand.exists():
                return str(cand)
        return None

    def version(self) -> str | None:
        binary = self.find_binary()
        if not binary:
            return None
        try:
            proc = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            return out.splitlines()[0].strip() if out else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    @abstractmethod
    def build_command(self, req: AgentRunRequest) -> list[str]:
        """Construct the exact CLI invocation for the requested mode."""

    @abstractmethod
    def instruction_filename(self) -> str:
        """Primary workspace instruction file name (CLAUDE.md or GEMINI.md)."""

    @abstractmethod
    def mcp_config_snippet(
        self,
        *,
        http_url: str | None = None,
        stdio_command: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return the MCP registration snippet for this CLI."""

    @abstractmethod
    def install_hint(self) -> str:
        """One-line plain-language installation command for this CLI."""

    def extra_env(self, req: AgentRunRequest) -> dict[str, str]:
        return {}

    def run(self, req: AgentRunRequest) -> AgentRunResult:
        cmd = self.build_command(req)
        env = os.environ.copy()
        env.update(self.extra_env(req))
        env.update(req.env_overrides)
        started = time.monotonic()

        if req.mode == RunMode.INTERACTIVE:
            try:
                proc = subprocess.run(cmd, cwd=str(req.cwd), env=env)
                duration = time.monotonic() - started
                return AgentRunResult(
                    agent=self.name,
                    command=cmd,
                    returncode=proc.returncode,
                    stdout="",
                    stderr="",
                    duration_sec=duration,
                )
            except FileNotFoundError as exc:
                return AgentRunResult(
                    agent=self.name,
                    command=cmd,
                    returncode=127,
                    stdout="",
                    stderr=str(exc),
                    duration_sec=time.monotonic() - started,
                )

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(req.cwd),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=req.timeout_sec,
            )
            duration = time.monotonic() - started
            combined = f"{proc.stdout}\n{proc.stderr}"
            if req.log_file:
                req.log_file.parent.mkdir(parents=True, exist_ok=True)
                req.log_file.write_text(combined, encoding="utf-8")
            return AgentRunResult(
                agent=self.name,
                command=cmd,
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_sec=duration,
                rate_limited=detect_rate_limit(combined),
                stop_question=extract_chain_stop(combined),
            )
        except subprocess.TimeoutExpired as exc:
            duration = time.monotonic() - started
            out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            if req.log_file:
                req.log_file.parent.mkdir(parents=True, exist_ok=True)
                req.log_file.write_text(f"{out}\n{err}\n[TIMED OUT after {req.timeout_sec}s]\n", encoding="utf-8")
            return AgentRunResult(
                agent=self.name,
                command=cmd,
                returncode=124,
                stdout=out,
                stderr=err,
                duration_sec=duration,
                timed_out=True,
            )
        except FileNotFoundError as exc:
            return AgentRunResult(
                agent=self.name,
                command=cmd,
                returncode=127,
                stdout="",
                stderr=str(exc),
                duration_sec=time.monotonic() - started,
            )

    def ask_once(
        self,
        prompt: str,
        cwd: Path | None = None,
        model: str = "",
        timeout_sec: int = 90,
    ) -> str | None:
        if not self.find_binary():
            return None
        res = self.run(
            AgentRunRequest(
                prompt=prompt,
                cwd=cwd or Path.cwd(),
                mode=RunMode.READ_ONLY,
                model=model,
                timeout_sec=timeout_sec,
            )
        )
        if res.ok and res.stdout.strip():
            return res.stdout.strip()
        return None
