"""Vanilla Safety Guardrails: Do-No-Harm Boundary & Secret/PII Leak Prevention.

Prevents the #1 real-world risk for beginners, doctors, and kids using AI coding agents:
accidentally committing/pushing API keys, hardcoded passwords, private keys, tracked `.env`
files, emails, phone numbers, or real medical/personal data (PHI/PII) to GitHub.
"""

from __future__ import annotations

import re
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DO_NO_HARM_RULES: tuple[str, ...] = (
    "Refuse building malware, exploits, phishing kits, credential stealers, or tools for unauthorized system/account access.",
    "Refuse scraping private personal data, bypassing authentication/security controls, or creating deceptive/fraudulent dark patterns.",
    "Protect privacy: keep all test data and fixtures strictly synthetic — NEVER commit, hardcode, or log real API keys, passwords, patient/medical data, personal emails, or phone numbers.",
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

# High-confidence secret & identity patterns -> severity = "error" (always blocks commit/push/go)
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
    (
        "possible-ssn",
        re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"),
        "Possible Social Security / national ID number detected — remove real personal IDs immediately.",
    ),
]

# Hardcoded password assignment detector (ignores common placeholders & env lookups)
PASSWORD_ASSIGN_RE = re.compile(
    r"""(?i)\b(?:db_password|database_password|admin_password|smtp_password|user_password|password|passwd|secret_key)\s*[:=]\s*["']([^"'\s]{6,})["']"""
)
PLACEHOLDER_TOKENS = (
    "example",
    "changeme",
    "change-me",
    "your_",
    "your-",
    "dummy",
    "fake",
    "synthetic",
    "placeholder",
    "test",
    "sample",
    "xxxx",
    "****",
    "redacted",
    "todo",
    "${",
    "<",
)

# Soft PII / PHI detectors -> warning by default, blocking error under `--strict`
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SYNTHETIC_EMAIL_DOMAINS = (
    "@example.com",
    "@example.org",
    "@example.net",
    "@test.local",
    "@localhost",
    "@users.noreply.github.com",
)

# International / structured phone numbers (requires explicit +country or (area) style to avoid random digits)
PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s.-]?(?:\(\d{1,4}\)|\d{1,4})[\s.-]?\d{2,4}[\s.-]?\d{2,4}(?:[\s.-]?\d{2,4})?|\(\d{3}\)\s?\d{3}-\d{4})(?!\w)"
)

# Real-looking medical / patient record field assignments (PHI guard)
MEDICAL_PII_RE = re.compile(
    r"""(?i)\b(?:patient_name|patient_id|medical_record_number|mrn|nhs_number|nir|diagnosis|date_of_birth|patient_dob)\s*[:=]\s*["']([^"']{3,})["']"""
)
SYNTHETIC_PATIENT_MARKERS = (
    "john doe",
    "jane doe",
    "test patient",
    "synthetic",
    "dummy",
    "fake",
    "example",
    "sample",
    "placeholder",
    "000000",
    "mrn-test",
    "demo",
)


@dataclass
class SafetyFinding:
    severity: str  # "error" (blocks commit/push/go) | "warning" (blocks in --strict mode)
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


def _looks_placeholder(val: str) -> bool:
    low = val.strip().lower()
    return any(tok in low for tok in PLACEHOLDER_TOKENS)


def scan_for_secrets_and_pii(
    root: Path,
    *,
    include_pii_warnings: bool = True,
    strict: bool = False,
    max_files: int = 1500,
) -> dict[str, Any]:
    """Scan a project folder for exposed API keys, passwords, private keys, tracked `.env`,
    emails, phone numbers, and real medical/personal data (PHI/PII).

    Fast, pure-Python, 100% offline.
    - `ok` is True when `errors == 0` (and when `strict=True`, `warnings == 0` too).
    """
    resolved = root.expanduser().resolve()
    findings: list[SafetyFinding] = []
    if not resolved.is_dir():
        return {
            "root": str(resolved),
            "scanned_files": 0,
            "errors": 0,
            "warnings": 0,
            "strict": strict,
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
        is_doc_like = name_lower.endswith((".md", ".lock", ".toml"))
        pii_sev = "error" if strict else "warning"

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

            # Hardcoded passwords (skip markdown docs)
            if not is_doc_like:
                pw_match = PASSWORD_ASSIGN_RE.search(line)
                if pw_match and not _looks_placeholder(pw_match.group(1)):
                    findings.append(
                        SafetyFinding(
                            severity="error",
                            rule="hardcoded-password",
                            path=rel,
                            line=lineno,
                            message="Possible hardcoded password/secret found — load it from environment variables instead.",
                        )
                    )

            if include_pii_warnings and not is_doc_like:
                for match in EMAIL_RE.findall(line):
                    low = match.lower()
                    if any(low.endswith(dom) for dom in SYNTHETIC_EMAIL_DOMAINS):
                        continue
                    findings.append(
                        SafetyFinding(
                            severity=pii_sev,
                            rule="possible-personal-email",
                            path=rel,
                            line=lineno,
                            message="Non-synthetic email address detected — replace with a fake `@example.com` address.",
                        )
                    )
                    break

                phone_match = PHONE_RE.search(line)
                if phone_match and "555-01" not in phone_match.group(0):
                    findings.append(
                        SafetyFinding(
                            severity=pii_sev,
                            rule="possible-phone-number",
                            path=rel,
                            line=lineno,
                            message="Possible personal phone number detected — never store real phone numbers in code or fixtures.",
                        )
                    )

                med_match = MEDICAL_PII_RE.search(line)
                if med_match:
                    val_low = med_match.group(1).strip().lower()
                    if not any(m in val_low for m in SYNTHETIC_PATIENT_MARKERS):
                        findings.append(
                            SafetyFinding(
                                severity=pii_sev,
                                rule="possible-medical-pii",
                                path=rel,
                                line=lineno,
                                message="Possible real patient/medical identifier detected — use synthetic placeholders (e.g. 'Jane Doe', 'MRN-TEST-001').",
                            )
                        )

    errors = sum(1 for f in findings if f.severity == "error")
    warnings = sum(1 for f in findings if f.severity == "warning")
    ok = (errors == 0 and warnings == 0) if strict else (errors == 0)
    return {
        "root": str(resolved),
        "scanned_files": scanned,
        "errors": errors,
        "warnings": warnings,
        "strict": strict,
        "ok": ok,
        "findings": [asdict(f) for f in findings],
    }


def render_git_safety_hook(*, strict: bool = True) -> str:
    """Render a cross-platform POSIX Git pre-commit/pre-push hook invoking Vanilla's Secret & PII Leak Guard."""
    strict_flag = " --strict" if strict else ""
    py = sys.executable.replace("\\", "/")
    return (
        "#!/usr/bin/env bash\n"
        "# Installed by Vanilla Secret & PII Leak Guard (blocks API keys, passwords, emails & medical/personal data)\n"
        "set -euo pipefail\n"
        'REPO_ROOT="$(git rev-parse --show-toplevel)"\n'
        "if command -v vanilla >/dev/null 2>&1; then\n"
        f'  vanilla safety check "$REPO_ROOT"{strict_flag}\n'
        "else\n"
        f'  "{py}" -m vanilla.cli safety check "$REPO_ROOT"{strict_flag}\n'
        "fi\n"
    )


def install_git_safety_hooks(repo_path: Path, *, strict: bool = True) -> list[Path]:
    """Install executable `.git/hooks/pre-commit` and `.git/hooks/pre-push` Secret & PII Leak Guards."""
    resolved = repo_path.expanduser().resolve()
    hooks_dir = resolved / ".git" / "hooks"
    if not (resolved / ".git").is_dir():
        raise FileNotFoundError(f"Not a Git repository: {resolved}")
    hooks_dir.mkdir(parents=True, exist_ok=True)
    script = render_git_safety_hook(strict=strict)
    installed: list[Path] = []
    for hook_name in ("pre-commit", "pre-push"):
        hook_file = hooks_dir / hook_name
        hook_file.write_text(script, encoding="utf-8")
        try:
            mode = hook_file.stat().st_mode
            hook_file.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass
        installed.append(hook_file)
    return installed
