"""LangGraph-powered non-skippable onboarding workflow (lazy exports to keep CLI startup instant)."""

from __future__ import annotations

from typing import Any

from vanilla.onboarding.state import (
    ONBOARDING_STEPS,
    OnboardingState,
    assert_prerequisites,
    validate_all_steps_completed,
)

_GRAPH_EXPORTS = {
    "NonInteractivePrompter",
    "RichTerminalPrompter",
    "build_onboarding_graph",
    "format_onboarding_steps_table",
    "run_onboarding",
}

__all__ = [
    "ONBOARDING_STEPS",
    "NonInteractivePrompter",
    "OnboardingState",
    "RichTerminalPrompter",
    "assert_prerequisites",
    "build_onboarding_graph",
    "format_onboarding_steps_table",
    "run_onboarding",
    "validate_all_steps_completed",
]


def __getattr__(name: str) -> Any:
    if name in _GRAPH_EXPORTS:
        from vanilla.onboarding import graph

        return getattr(graph, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
