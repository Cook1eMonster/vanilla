"""Tests for the strict 9-step LangGraph onboarding workflow, no-skip invariants, and checkpoint resume."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from vanilla.config import DEFAULT_CORE_INSTRUCTION, load_config
from vanilla.onboarding.graph import NonInteractivePrompter, build_onboarding_graph, run_onboarding
from vanilla.onboarding.state import (
    ONBOARDING_STEPS,
    assert_prerequisites,
    validate_all_steps_completed,
)


def test_cannot_skip_prerequisites() -> None:
    with pytest.raises(RuntimeError, match="missing required prior step"):
        assert_prerequisites({"completed_steps": ["welcome_and_overview"]}, "discover_hardware")

    # Works when all prior steps are complete
    assert_prerequisites(
        {"completed_steps": ["welcome_and_overview", "discover_environment"]},
        "discover_hardware",
    )


def test_full_onboarding_traverses_all_9_steps_and_generates_files(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "sample-project"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (proj / "main.py").write_text("def run():\n    return 42\n", encoding="utf-8")

    prompter = NonInteractivePrompter(
        overrides={
            "Which terminal AI CLI(s) do you want Vanilla configured for?": "both",
            "Which CLI should be the primary default?": "gemini",
            "Select project type (adjusts Librarian, guardrails, and sizing)": "brownfield",
        }
    )
    state = run_onboarding(home=home, prompter=prompter, project_path_default=proj)

    assert not state.get("aborted")
    assert validate_all_steps_completed(state) == []
    assert tuple(state["completed_steps"]) == ONBOARDING_STEPS

    cfg = load_config(home)
    assert cfg.onboarded is True
    assert cfg.user.primary_agent.value == "gemini"
    assert len(cfg.user.enabled_agents) == 2
    assert cfg.project is not None
    assert cfg.project.project_type.value == "brownfield"
    assert cfg.tools.clock_enabled is True
    assert cfg.tools.calculator_enabled is True
    assert cfg.tools.core_instruction == DEFAULT_CORE_INSTRUCTION

    # Verify both CLAUDE.md and GEMINI.md contain the exact honesty instruction & Zoom-In posture
    claude_md = (home / "generated" / "CLAUDE.md").read_text(encoding="utf-8")
    gemini_md = (home / "generated" / "GEMINI.md").read_text(encoding="utf-8")
    for text in (claude_md, gemini_md):
        assert DEFAULT_CORE_INSTRUCTION in text
        assert "calculate" in text
        assert "clock_now" in text
        assert "3-Step Zoom-In" in text  # brownfield activates Zoom-In!


class InterruptAfterStepPrompter(NonInteractivePrompter):
    """Raises KeyboardInterrupt on a chosen step to test SQLite checkpoint resume."""

    def __init__(self, fail_on_step: str):
        super().__init__()
        self.fail_on_step = fail_on_step
        self.seen_steps: list[str] = []

    def ask_text(self, label: str, default: str = "", *, step: str = "") -> str:
        self.seen_steps.append(step)
        if step == self.fail_on_step:
            raise KeyboardInterrupt("Simulated terminal exit")
        return super().ask_text(label, default, step=step)


def test_onboarding_resumes_from_sqlite_checkpoint_without_skipping(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "repo"
    proj.mkdir()

    # First run aborts mid-way during step 5 (discover_project)
    p1 = InterruptAfterStepPrompter(fail_on_step="discover_project")
    with pytest.raises(KeyboardInterrupt):
        run_onboarding(home=home, prompter=p1, project_path_default=proj, thread_id="resume-test")

    # Inspect persisted checkpoint: steps 1..5 are saved, step 6 (discover_project) is NOT done yet
    con = sqlite3.connect(str(home / "onboarding.sqlite"))
    try:
        saver = SqliteSaver(con)
        app = build_onboarding_graph(NonInteractivePrompter(), home=home, checkpointer=saver)
        snap = app.get_state({"configurable": {"thread_id": "resume-test"}})
        done_so_far = snap.values.get("completed_steps", [])
        assert done_so_far == list(ONBOARDING_STEPS[:5])
    finally:
        con.close()

    # Second run resumes at step 5 and completes steps 5..9 without skipping or re-asking steps 1..4
    p2 = NonInteractivePrompter()
    final_state = run_onboarding(home=home, prompter=p2, project_path_default=proj, thread_id="resume-test")
    assert validate_all_steps_completed(final_state) == []
    assert tuple(final_state["completed_steps"]) == ONBOARDING_STEPS


class LaneEditingPrompter(NonInteractivePrompter):
    """Exercises adding and removing lanes interactively during Step 6."""

    def __init__(self) -> None:
        super().__init__()
        self._lane_actions = iter(["add", "remove", "accept"])

    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str:
        if step == "configure_lanes" and label == "Lanes action":
            return next(self._lane_actions)
        if step == "configure_lanes" and label == "Which lane to remove?":
            return "primary" if "primary" in choices else choices[0]
        return super().ask_choice(label, choices, default, step=step)

    def ask_text(self, label: str, default: str = "", *, step: str = "") -> str:
        if step == "configure_lanes" and label.startswith("New lane name"):
            return "mobile"
        return super().ask_text(label, default, step=step)


def test_onboarding_allows_adding_and_removing_lanes(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "app"
    proj.mkdir()
    state: dict[str, Any] = run_onboarding(home=home, prompter=LaneEditingPrompter(), project_path_default=proj)
    lane_names = [ln["name"] for ln in state["lanes"]]
    assert "mobile" in lane_names
    assert "primary" not in lane_names
