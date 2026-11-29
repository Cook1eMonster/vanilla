"""Agent backends for Claude Code and Gemini CLI."""

from vanilla.agents.base import AgentBackend, AgentRunRequest, AgentRunResult, RunMode
from vanilla.agents.claude import ClaudeBackend
from vanilla.agents.gemini import GeminiBackend
from vanilla.agents.registry import all_backends, ask_llm, detect_installed_agents, get_backend

__all__ = [
    "AgentBackend",
    "AgentRunRequest",
    "AgentRunResult",
    "ClaudeBackend",
    "GeminiBackend",
    "RunMode",
    "all_backends",
    "ask_llm",
    "detect_installed_agents",
    "get_backend",
]
