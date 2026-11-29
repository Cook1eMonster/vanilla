"""Registry for Claude Code & Gemini CLI backends plus optional LLM helper."""

from __future__ import annotations

import os
from pathlib import Path

from vanilla.agents.base import AgentBackend
from vanilla.agents.claude import ClaudeBackend
from vanilla.agents.gemini import GeminiBackend
from vanilla.config import AgentName, ToolAvailability

_BACKENDS: dict[AgentName, AgentBackend] = {
    AgentName.CLAUDE: ClaudeBackend(),
    AgentName.GEMINI: GeminiBackend(),
}


def get_backend(name: AgentName | str) -> AgentBackend:
    agent = AgentName(name) if isinstance(name, str) else name
    return _BACKENDS[agent]


def all_backends() -> list[AgentBackend]:
    return list(_BACKENDS.values())


def detect_installed_agents() -> dict[AgentName, ToolAvailability]:
    out: dict[AgentName, ToolAvailability] = {}
    for name, backend in _BACKENDS.items():
        binary = backend.find_binary()
        out[name] = ToolAvailability(
            installed=bool(binary),
            path=binary,
            version=backend.version() if binary else None,
        )
    return out


def ask_llm(
    prompt: str,
    preferred_agent: AgentName = AgentName.CLAUDE,
    cwd: Path | None = None,
    allow_cli: bool = True,
) -> tuple[str | None, str]:
    """Ask Claude or Gemini a short question for interactive guidance.

    Order:
    1. Preferred installed CLI (`claude` or `gemini`), if `allow_cli=True`.
    2. Optional direct API call if `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` is set and SDK installed.
    3. Graceful `(None, 'offline')` fallback so onboarding never fails without network/keys.
    """
    if allow_cli:
        order = [preferred_agent] + [a for a in AgentName if a != preferred_agent]
        for agent in order:
            backend = get_backend(agent)
            if backend.find_binary():
                answer = backend.ask_once(prompt, cwd=cwd, timeout_sec=60)
                if answer:
                    return answer, f"cli:{agent.value}"

    # Optional direct API fallback (zero hard dependency)
    if preferred_agent == AgentName.CLAUDE and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            import anthropic  # type: ignore[import-not-found]

            client = anthropic.Anthropic()
            msg = client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=512,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(getattr(block, "text", "") for block in msg.content).strip()
            if text:
                return text, "api:anthropic"
        except Exception:
            pass

    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        try:
            from google import genai  # type: ignore[import-not-found]

            client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
            resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
            text = (getattr(resp, "text", "") or "").strip()
            if text:
                return text, "api:gemini"
        except Exception:
            pass

    return None, "offline"
