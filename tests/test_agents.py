"""Tests for Claude Code and Gemini CLI backend adapters."""

from __future__ import annotations

from pathlib import Path

from vanilla.agents.base import AgentRunRequest, RunMode, detect_rate_limit, extract_chain_stop
from vanilla.agents.claude import ClaudeBackend
from vanilla.agents.gemini import GeminiBackend


def test_claude_commands_for_all_modes(tmp_path: Path) -> None:
    backend = ClaudeBackend()

    headless = backend.build_command(
        AgentRunRequest(
            prompt="build X",
            cwd=tmp_path,
            mode=RunMode.HEADLESS,
            model="opus",
            effort="high",
            session_name="chain-X1",
        )
    )
    assert "-p" in headless
    assert "--permission-mode" in headless and "auto" in headless
    assert "--model" in headless and "opus" in headless
    assert "--effort" in headless and "high" in headless

    ro = backend.build_command(
        AgentRunRequest(
            prompt="audit",
            cwd=tmp_path,
            mode=RunMode.READ_ONLY,
            allowed_write_file="executive-brief.md",
        )
    )
    assert "dontAsk" in ro
    assert "--allowedTools" in ro
    assert any("Edit(executive-brief.md)" in part for part in ro)

    interactive = backend.build_command(
        AgentRunRequest(
            prompt="hello",
            cwd=tmp_path,
            mode=RunMode.INTERACTIVE,
            remote_control=True,
            session_name="Coordinator",
        )
    )
    assert "--remote-control" in interactive
    assert "Coordinator" in interactive


def test_gemini_commands_for_all_modes(tmp_path: Path) -> None:
    backend = GeminiBackend()

    headless = backend.build_command(
        AgentRunRequest(prompt="build Y", cwd=tmp_path, mode=RunMode.HEADLESS, model="gemini-2.5-pro")
    )
    assert "-p" in headless
    assert "--yolo" in headless
    assert "--model" in headless and "gemini-2.5-pro" in headless

    ro = backend.build_command(AgentRunRequest(prompt="audit", cwd=tmp_path, mode=RunMode.READ_ONLY))
    assert "-p" in ro
    assert "--yolo" not in ro

    interactive = backend.build_command(
        AgentRunRequest(prompt="start coordinator", cwd=tmp_path, mode=RunMode.INTERACTIVE)
    )
    assert "-i" in interactive


def test_mcp_snippets_and_parsers() -> None:
    c_snip = ClaudeBackend().mcp_config_snippet(http_url="http://127.0.0.1:8766/mcp")
    g_snip = GeminiBackend().mcp_config_snippet(http_url="http://127.0.0.1:8766/mcp")
    assert c_snip["mcpServers"]["vanilla"]["type"] == "http"
    assert g_snip["mcpServers"]["vanilla"]["httpUrl"] == "http://127.0.0.1:8766/mcp"

    assert detect_rate_limit("Error 429: Resource_Exhausted quota exceeded")
    assert not detect_rate_limit("All tests passed cleanly.")
    assert extract_chain_stop("info\nCHAIN-STOP: Should we rename the table?") == "Should we rename the table?"
