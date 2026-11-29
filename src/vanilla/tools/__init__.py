"""Built-in tools exposed via CLI and Vanilla's MCP server."""

from vanilla.tools.calculator import calculate
from vanilla.tools.clock import (
    clock_diff,
    clock_now,
    render_clock_hook_bash,
    render_clock_hook_powershell,
)
from vanilla.tools.librarian import BuiltinLibrarian

__all__ = [
    "BuiltinLibrarian",
    "calculate",
    "clock_diff",
    "clock_now",
    "render_clock_hook_bash",
    "render_clock_hook_powershell",
]
