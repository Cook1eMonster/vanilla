"""Strict state definition and non-skippable step invariants for Vanilla's LangGraph onboarding."""

from __future__ import annotations

from typing import Any, TypedDict

ONBOARDING_STEPS: tuple[str, ...] = (
    "welcome_and_overview",
    "discover_environment",
    "discover_hardware",
    "discover_objectives",
    "provision_software",
    "discover_project",
    "setup_github_and_cicd",
    "configure_lanes",
    "configure_budget_and_accounting",
    "configure_weekly_routine",
    "configure_tools_and_rules",
    "review_and_apply",
)


class OnboardingState(TypedDict, total=False):
    completed_steps: list[str]
    current_step: str
    overview_acknowledged: bool
    environment: dict[str, Any]
    hardware: dict[str, Any]
    user_profile: dict[str, Any]
    install_plan: dict[str, Any]
    project: dict[str, Any]
    repo_inspection: dict[str, Any]
    github_cicd: dict[str, Any]
    lanes: list[dict[str, Any]]
    accountant: dict[str, Any]
    weekly_routine: dict[str, Any]
    tools: dict[str, Any]
    researcher: dict[str, Any]
    metrics: dict[str, Any]
    applied_paths: list[str]
    config_saved_path: str
    aborted: bool


def required_prerequisites(step: str) -> tuple[str, ...]:
    idx = ONBOARDING_STEPS.index(step)
    return ONBOARDING_STEPS[:idx]


def assert_prerequisites(state: OnboardingState, step: str) -> None:
    """Enforce that no earlier onboarding step was skipped."""
    completed = set(state.get("completed_steps") or [])
    missing = [req for req in required_prerequisites(step) if req not in completed]
    if missing:
        raise RuntimeError(
            f"Cannot execute onboarding step '{step}' — missing required prior step(s): {', '.join(missing)}"
        )


def mark_completed(state: OnboardingState, step: str) -> list[str]:
    completed = list(state.get("completed_steps") or [])
    if step not in completed:
        completed.append(step)
    return completed


def validate_all_steps_completed(state: OnboardingState) -> list[str]:
    """Return list of any missing steps (empty list means all 9 steps finished in order)."""
    completed = set(state.get("completed_steps") or [])
    return [step for step in ONBOARDING_STEPS if step not in completed]
