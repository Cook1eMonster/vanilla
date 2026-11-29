"""Gemini CLI adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentBackend, AgentRunRequest, RunMode
from vanilla.config import AgentName


class GeminiBackend(AgentBackend):
    name = AgentName.GEMINI
    binary_name = "gemini"

    def candidate_paths(self) -> list[Path]:
        home = Path.home()
        return [
            home / ".local" / "bin" / "gemini",
            home / ".npm-global" / "bin" / "gemini",
            home / "AppData" / "Roaming" / "npm" / "gemini.cmd",
        ]

    def instruction_filename(self) -> str:
        return "GEMINI.md"

    def install_hint(self) -> str:
        return "npm install -g @google/gemini-cli   (or run via: npx @google/gemini-cli)"

    def build_command(self, req: AgentRunRequest) -> list[str]:
        binary = self.find_binary() or self.binary_name

        if req.mode == RunMode.INTERACTIVE:
            cmd = [binary]
            if req.model:
                cmd += ["--model", req.model]
            if req.prompt:
                cmd += ["-i", req.prompt]
            return cmd

        if req.mode == RunMode.READ_ONLY:
            # Gemini CLI supports read-only / non-destructive headless queries via -p without yolo.
            cmd = [binary, "-p", req.prompt]
            if req.model:
                cmd += ["--model", req.model]
            return cmd

        # HEADLESS unattended lane / weekly routine execution
        cmd = [binary, "-p", req.prompt, "--yolo"]
        if req.model:
            cmd += ["--model", req.model]
        return cmd

    def mcp_config_snippet(
        self,
        *,
        http_url: str | None = None,
        stdio_command: list[str] | None = None,
    ) -> dict[str, Any]:
        if http_url:
            return {"mcpServers": {"vanilla": {"httpUrl": http_url}}}
        cmd = stdio_command or ["vanilla", "mcp", "serve", "--transport", "stdio"]
        return {"mcpServers": {"vanilla": {"command": cmd[0], "args": cmd[1:]}}}
