"""Non-agentic credential detection, account-creation guides, and safe local key storage.

Stores optional API keys ONLY in `~/.vanilla/.env` (chmod 600 on POSIX) — NEVER in any project repo.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from vanilla.config import AgentName, ExperienceLevel, vanilla_home


@dataclass
class CredentialStatus:
    provider: AgentName
    connected: bool
    method: str  # cli_session | api_key | missing
    detail: str


def detect_provider_credentials(
    provider: AgentName, *, home: Path | None = None
) -> CredentialStatus:
    """Check whether Anthropic (Claude) or Google (Gemini) credentials are already present."""
    env_file = (home or vanilla_home()) / ".env"
    stored_env = _read_dotenv(env_file)

    if provider == AgentName.CLAUDE:
        if os.environ.get("ANTHROPIC_API_KEY") or stored_env.get("ANTHROPIC_API_KEY"):
            return CredentialStatus(
                provider=provider, connected=True, method="api_key", detail="ANTHROPIC_API_KEY found"
            )
        claude_creds = Path.home() / ".claude" / ".credentials.json"
        if claude_creds.is_file() and claude_creds.stat().st_size > 10:
            return CredentialStatus(
                provider=provider,
                connected=True,
                method="cli_session",
                detail="Claude Code CLI signed in",
            )
        return CredentialStatus(
            provider=provider, connected=False, method="missing", detail="Not signed in yet"
        )

    # Gemini / Google
    if (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or stored_env.get("GEMINI_API_KEY")
        or stored_env.get("GOOGLE_API_KEY")
    ):
        return CredentialStatus(
            provider=provider, connected=True, method="api_key", detail="GEMINI_API_KEY found"
        )
    gemini_dir = Path.home() / ".gemini"
    for cand in (gemini_dir / "oauth_creds.json", gemini_dir / "google_accounts.json"):
        if cand.is_file() and cand.stat().st_size > 10:
            return CredentialStatus(
                provider=provider,
                connected=True,
                method="cli_session",
                detail="Gemini CLI signed in",
            )
    return CredentialStatus(
        provider=provider, connected=False, method="missing", detail="Not signed in yet"
    )


def _read_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _save_dotenv_value(env_var: str, value: str, *, home: Path | None = None) -> Path:
    env_file = (home or vanilla_home()) / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    current = _read_dotenv(env_file)
    current[env_var] = value
    lines = [
        "# Vanilla local secrets — NEVER commit this file to Git.",
        *(f"{k}={v}" for k, v in sorted(current.items())),
        "",
    ]
    env_file.write_text("\n".join(lines), encoding="utf-8")
    try:
        env_file.chmod(0o600)
    except OSError:
        pass
    return env_file


def save_api_key(provider: AgentName, api_key: str, *, home: Path | None = None) -> Path:
    """Save an API key safely into `~/.vanilla/.env` (never inside any git repo)."""
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    env_var = "ANTHROPIC_API_KEY" if provider == AgentName.CLAUDE else "GEMINI_API_KEY"
    env_file = _save_dotenv_value(env_var, cleaned, home=home)
    os.environ[env_var] = cleaned
    return env_file


# ---------------------------------------------------------------------------
# Scoped GitHub identity for agent runs
# ---------------------------------------------------------------------------

AGENT_GH_TOKEN_VAR = "VANILLA_AGENT_GH_TOKEN"
_GITHUB_CREDENTIAL_KEY = "credential.https://github.com.helper"


def agent_github_token(*, home: Path | None = None) -> str:
    """Return the narrowly scoped GitHub token agents should run with, or "" when none is stored."""
    from_env = os.environ.get(AGENT_GH_TOKEN_VAR, "").strip()
    if from_env:
        return from_env
    return _read_dotenv((home or vanilla_home()) / ".env").get(AGENT_GH_TOKEN_VAR, "").strip()


def save_agent_github_token(token: str, *, home: Path | None = None) -> Path:
    """Store the agents' scoped GitHub token in `~/.vanilla/.env` (never inside any git repo)."""
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("Token cannot be empty.")
    return _save_dotenv_value(AGENT_GH_TOKEN_VAR, cleaned, home=home)


def agent_git_env(home: Path | None = None) -> dict[str, str]:
    """Environment that makes `gh` and HTTPS `git` in an agent run use the scoped token.

    Returns {} when no token is stored, so agents keep inheriting the owner's login as before.
    `GH_TOKEN` covers the `gh` CLI. For `git`, the per-process config below replaces the GitHub
    credential helper with `gh auth git-credential`, which answers with `GH_TOKEN`. Remotes that
    use SSH are not affected by any of this.
    """
    token = agent_github_token(home=home)
    if not token:
        return {}
    env = {"GH_TOKEN": token, "GITHUB_TOKEN": token, "GIT_TERMINAL_PROMPT": "0"}
    if shutil.which("gh"):
        try:
            start = int(os.environ.get("GIT_CONFIG_COUNT", "0") or "0")
        except ValueError:
            start = 0
        # An empty value clears helpers inherited from the owner's git config; the next one sets ours.
        for offset, value in enumerate(("", "!gh auth git-credential")):
            env[f"GIT_CONFIG_KEY_{start + offset}"] = _GITHUB_CREDENTIAL_KEY
            env[f"GIT_CONFIG_VALUE_{start + offset}"] = value
        env["GIT_CONFIG_COUNT"] = str(start + 2)
    return env


def credential_guide(provider: AgentName, level: ExperienceLevel) -> str:
    """Short, crystal-clear, level-adapted sign-in & account creation guide."""
    if provider == AgentName.CLAUDE:
        if level == ExperienceLevel.NOOB:
            return (
                "How to connect Claude (2 minutes):\n"
                "  1. No account yet? Sign up at https://claude.ai (or https://console.anthropic.com for pay-as-you-go).\n"
                "  2. Easiest way (subscription): run `claude` in a terminal and follow the browser sign-in.\n"
                "  3. Or paste an Anthropic API key below (saved privately on this computer only)."
            )
        if level == ExperienceLevel.PRO:
            return (
                "Claude auth: run `claude login` (OAuth subscription) or set `ANTHROPIC_API_KEY` "
                "(https://console.anthropic.com)."
            )
        return (
            "Connect Claude (Anthropic):\n"
            "  • Subscription: create/use your account at https://claude.ai, then run `claude` to sign in.\n"
            "  • API key: get one at https://console.anthropic.com and paste it below (saved only in `~/.vanilla/.env`)."
        )

    # Gemini / Google
    if level == ExperienceLevel.NOOB:
        return (
            "How to connect Gemini (2 minutes — has a free tier!):\n"
            "  1. Use any Google account at https://aistudio.google.com/apikey to get a free Gemini key.\n"
            "  2. Or run `gemini` in a terminal and sign in with your Google account.\n"
            "  3. Paste your Gemini API key below (saved privately on this computer only)."
        )
    if level == ExperienceLevel.PRO:
        return (
            "Gemini auth: run `gemini` (Google OAuth) or set `GEMINI_API_KEY` "
            "(https://aistudio.google.com/apikey)."
        )
    return (
        "Connect Gemini (Google):\n"
        "  • Google sign-in: run `gemini` in your terminal and sign in with Google.\n"
        "  • API key (free tier available): create one at https://aistudio.google.com/apikey and paste it below."
    )
