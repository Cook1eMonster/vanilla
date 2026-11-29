"""Claude Code CLI adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentBackend, AgentRunRequest, RunMode
from vanilla.config import AgentName


class ClaudeBackend(AgentBackend):
    name = AgentName.CLAUDE
    binary_name = "claude"

    def candidate_paths(self) -> list[Path]:
        home = Path.home()
        return [
            home / ".local" / "bin" / "claude",
            home / ".local" / "bin" / "claude.exe",
            home / ".npm-global" / "bin" / "claude",
            home / "AppData" / "Roaming" / "npm" / "claude.cmd",
            home / "AppData" / "Roaming" / "npm" / "claude.exe",
        ]

    def instruction_filename(self) -> str:
        return "CLAUDE.md"

    def install_hint(self) -> str:
        return "curl -fsSL https://claude.ai/install.sh | bash   (Windows and other options: https://code.claude.com/docs/en/setup)"

    def extra_env(self, req: AgentRunRequest) -> dict[str, str]:
        env: dict[str, str] = {}
        if req.mode == RunMode.INTERACTIVE:
            # Keep tiny background watchers (like lane question watchers) alive under memory pressure.
            env["CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP"] = "1"
        return env

    def build_command(self, req: AgentRunRequest) -> list[str]:
        binary = self.find_binary() or self.binary_name

        if req.mode == RunMode.INTERACTIVE:
            cmd = [binary]
            if req.remote_control:
                cmd += ["--remote-control", req.session_name or "Coordinator"]
            if req.model:
                cmd += ["--model", req.model]
            if req.effort:
                cmd += ["--effort", req.effort]
            if req.session_id:
                cmd += ["--session-id", req.session_id]
            if req.prompt:
                cmd.append(req.prompt)
            return cmd

        if req.mode == RunMode.READ_ONLY:
            cmd = [binary, "-p", req.prompt, "--permission-mode", "dontAsk"]
            if req.session_name:
                cmd += ["--name", req.session_name]
            if req.model:
                cmd += ["--model", req.model]
            if req.mcp_config_path:
                cmd += ["--strict-mcp-config", "--mcp-config", str(req.mcp_config_path)]
            allowed = ["Read", "Grep", "Glob", "mcp__vanilla"]
            tools = ["Read", "Grep", "Glob"]
            if req.allowed_write_file:
                tools += ["Edit", "Write"]
                allowed.append(f"Edit({req.allowed_write_file})")
                allowed.append(f"Write({req.allowed_write_file})")
            cmd += ["--tools", ",".join(tools), "--allowedTools", ",".join(allowed)]
            return cmd

        # Default: HEADLESS build-chain / weekly librarian execution
        cmd = [binary, "-p", req.prompt, "--permission-mode", "auto"]
        if req.session_name:
            cmd += ["--name", req.session_name]
        if req.model:
            cmd += ["--model", req.model]
        if req.effort:
            cmd += ["--effort", req.effort]
        if req.mcp_config_path:
            cmd += ["--mcp-config", str(req.mcp_config_path)]
        return cmd

    def mcp_config_snippet(
        self,
        *,
        http_url: str | None = None,
        stdio_command: list[str] | None = None,
    ) -> dict[str, Any]:
        if http_url:
            return {"mcpServers": {"vanilla": {"type": "http", "url": http_url}}}
        cmd = stdio_command or ["vanilla", "mcp", "serve", "--transport", "stdio"]
        return {"mcpServers": {"vanilla": {"command": cmd[0], "args": cmd[1:]}}}
