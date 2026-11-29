"""Strict state definition and non-skippable step invariants for Vanilla's 2-phase LangGraph onboarding.

Phase 1 (Steps 1-3, non-agentic questionnaire — zero AI required):
  1. profile_and_level       — Name/alias, about you, age, experience level (noob | normal | pro)
  2. choose_primary_agent    — Primary agent (claude | gemini), second agent now or later, auto-failover
  3. connect_credentials     — Detect/connect Anthropic and/or Google credentials (can continue with 1)

Phase 2 (Steps 4-14, AI-superpowered conversational onboarding — level-adapted to noob/normal/pro):
  4. welcome_and_overview
  5. discover_environment
  6. discover_hardware
  7. provision_software
  8. discover_project
  9. setup_github_and_cicd
 10. configure_lanes
 11. configure_budget_and_accounting
 12. configure_weekly_routine
 13. configure_tools_and_rules
 14. review_and_apply
"""

from __future__ import annotations

from typing import Any, TypedDict

PHASE1_NON_AGENTIC_STEPS: tuple[str, ...] = (
    "profile_and_level",
    "choose_primary_agent",
    "connect_credentials",
)

PHASE2_AI_STEPS: tuple[str, ...] = (
    "welcome_and_overview",
    "discover_environment",
    "discover_hardware",
    "provision_software",
    "discover_project",
    "setup_github_and_cicd",
    "configure_lanes",
    "configure_budget_and_accounting",
    "configure_weekly_routine",
    "configure_tools_and_rules",
    "review_and_apply",
)

ONBOARDING_STEPS: tuple[str, ...] = PHASE1_NON_AGENTIC_STEPS + PHASE2_AI_STEPS


class OnboardingState(TypedDict, total=False):
    completed_steps: list[str]
    current_step: str
    ai_unlocked: bool
    user_profile: dict[str, Any]
    credentials: dict[str, Any]
    overview_acknowledged: bool
    environment: dict[str, Any]
    hardware: dict[str, Any]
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
    """Return list of any missing steps (empty list means all 14 steps finished in order)."""
    completed = set(state.get("completed_steps") or [])
    return [step for step in ONBOARDING_STEPS if step not in completed]
