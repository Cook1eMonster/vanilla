"""Vanilla Safety Guardrails: Do-No-Harm Boundary & Secret/PII Leak Prevention.

Prevents the #1 real-world risk for beginners, doctors, and kids using AI coding agents:
accidentally committing/pushing API keys, private keys, tracked `.env` files, or real
personal/patient data (emails, phone numbers) to a public GitHub repository.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DO_NO_HARM_RULES: tuple[str, ...] = (
    "Refuse building malware, exploits, phishing kits, credential stealers, or tools for unauthorized system/account access.",
    "Refuse scraping private personal data, bypassing authentication/security controls, or creating deceptive/fraudulent dark patterns.",
    "Protect privacy: keep all test data and fixtures strictly synthetic — NEVER commit, hardcode, or log real API keys, passwords, patient data, personal emails, or phone numbers.",
    "Default new GitHub repositories to `--private` unless the owner explicitly asks to make them public.",
)

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".mypy_cache",
}

TEXT_MAX_BYTES = 512_000

# High-confidence secret patterns -> severity = "error" (blocks `vanilla go`)
SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "anthropic-api-key",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b"),
        "Possible Anthropic API key found — move it to `~/.vanilla/.env` and rotate it if already pushed.",
    ),
    (
        "openai-or-stripe-secret",
        re.compile(r"\b(?:sk-proj-|sk_live_)[A-Za-z0-9_-]{16,}\b"),
        "Possible live API secret key found — move it to `.env` (gitignored) and rotate it if exposed.",
    ),
    (
        "google-api-key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
        "Possible Google/Gemini API key found — move it to `~/.vanilla/.env` instead of committing it.",
    ),
    (
        "github-token",
        re.compile(r"\b(?:ghp_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,})\b"),
        "Possible GitHub personal access token found — revoke and use `gh auth login` instead.",
    ),
    (
        "aws-access-key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "Possible AWS access key ID found — remove from code and store in environment variables.",
    ),
    (
        "private-key-block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
        "Private cryptographic key block found in repo — never commit private keys.",
    ),
]

# Soft PII check -> severity = "warning" (alerts user without false-blocking normal docs)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SYNTHETIC_EMAIL_DOMAINS = (
    "@example.com",
    "@example.org",
    "@example.net",
    "@test.local",
    "@localhost",
    "@users.noreply.github.com",
)


@dataclass
class SafetyFinding:
    severity: str  # "error" (blocks push/go) | "warning" (review)
    rule: str
    path: str
    line: int
    message: str


def _is_git_tracked(repo: Path, rel_path: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), "ls-files", "--error-unmatch", rel_path],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def scan_for_secrets_and_pii(
    root: Path,
    *,
    include_pii_warnings: bool = True,
    max_files: int = 1500,
) -> dict[str, Any]:
    """Scan a project folder for exposed API keys, private keys, tracked `.env`, and potential PII.

    Fast, pure-Python, 100% offline. Returns structured findings with `ok` (True if 0 errors).
    """
    resolved = root.expanduser().resolve()
    findings: list[SafetyFinding] = []
    if not resolved.is_dir():
        return {
            "root": str(resolved),
            "scanned_files": 0,
            "errors": 0,
            "warnings": 0,
            "ok": True,
            "findings": [],
        }

    is_git_repo = (resolved / ".git").exists()
    scanned = 0

    for path in sorted(resolved.rglob("*")):
        if scanned >= max_files:
            break
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue

        rel = str(path.relative_to(resolved))
        name_lower = path.name.lower()

        # Flag tracked `.env` files (ignore `.env.example` / `.env.sample` / `.env.template`)
        if name_lower == ".env" or (
            name_lower.startswith(".env.")
            and not any(s in name_lower for s in ("example", "sample", "template"))
        ):
            if not is_git_repo or _is_git_tracked(resolved, rel):
                findings.append(
                    SafetyFinding(
                        severity="error",
                        rule="tracked-env-file",
                        path=rel,
                        line=1,
                        message="A `.env` secrets file is present/tracked in this repo. Add `.env` to `.gitignore` and remove it from Git history.",
                    )
                )
            continue

        try:
            size = path.stat().st_size
            if size == 0 or size > TEXT_MAX_BYTES:
                continue
            raw = path.read_bytes()
        except OSError:
            continue

        if b"\x00" in raw[:4096]:
            continue  # binary file

        text = raw.decode("utf-8", errors="ignore")
        scanned += 1

        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule_name, pattern, msg in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        SafetyFinding(
                            severity="error",
                            rule=rule_name,
                            path=rel,
                            line=lineno,
                            message=msg,
                        )
                    )
            if include_pii_warnings and not name_lower.endswith((".md", ".lock", ".toml")):
                for match in EMAIL_RE.findall(line):
                    low = match.lower()
                    if any(low.endswith(dom) for dom in SYNTHETIC_EMAIL_DOMAINS):
                        continue
                    findings.append(
                        SafetyFinding(
                            severity="warning",
                            rule="possible-personal-email",
                            path=rel,
                            line=lineno,
                            message="Non-synthetic email address detected in code/fixture — replace with a fake `@example.com` address.",
                        )
                    )
                    break  # at most 1 warning per line

    errors = sum(1 for f in findings if f.severity == "error")
    warnings = sum(1 for f in findings if f.severity == "warning")
    return {
        "root": str(resolved),
        "scanned_files": scanned,
        "errors": errors,
        "warnings": warnings,
        "ok": errors == 0,
        "findings": [asdict(f) for f in findings],
    }
