"""Tests for the strict 2-phase, 14-step LangGraph onboarding workflow, no-skip invariants, and checkpoint resume."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import DEFAULT_CORE_INSTRUCTION, ExperienceLevel, load_config
from vanilla.onboarding.graph import NonInteractivePrompter, build_onboarding_graph, run_onboarding
from vanilla.onboarding.state import (
    ONBOARDING_STEPS,
    PHASE1_NON_AGENTIC_STEPS,
    assert_prerequisites,
    validate_all_steps_completed,
)

runner = CliRunner()


def test_cannot_skip_prerequisites() -> None:
    with pytest.raises(RuntimeError, match="missing required prior step"):
        assert_prerequisites({"completed_steps": ["profile_and_level"]}, "connect_credentials")

    # Works when all prior steps are complete
    assert_prerequisites(
        {"completed_steps": ["profile_and_level", "choose_primary_agent"]},
        "connect_credentials",
    )


def test_full_2phase_onboarding_traverses_all_14_steps_and_adapts_level(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "sample-project"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (proj / "main.py").write_text("def run():\n    return 42\n", encoding="utf-8")

    prompter = NonInteractivePrompter(
        overrides={
            "Your name or alias": "DrAlex",
            "A little about you (e.g. doctor, student, founder, hobbyist)": "doctor building hospital tools",
            "Your age (optional — press Enter to skip)": "38",
            "Your software dev experience (switchable anytime via `vanilla level`)": "noob",
            "Primary AI agent": "gemini",
            "Project type": "brownfield",
        }
    )
    state = run_onboarding(home=home, prompter=prompter, project_path_default=proj)

    assert not state.get("aborted")
    assert validate_all_steps_completed(state) == []
    assert tuple(state["completed_steps"]) == ONBOARDING_STEPS
    assert len(ONBOARDING_STEPS) == 14

    cfg = load_config(home)
    assert cfg.onboarded is True
    assert cfg.user.owner_name == "DrAlex"
    assert cfg.user.about == "doctor building hospital tools"
    assert cfg.user.age == 38
    assert cfg.user.experience_level == ExperienceLevel.NOOB
    # Continued with ONLY 1 provider (Gemini) — second can be added later!
    assert cfg.user.primary_agent.value == "gemini"
    assert [a.value for a in cfg.user.enabled_agents] == ["gemini"]
    assert cfg.project is not None
    assert cfg.project.project_type.value == "brownfield"

    # Verify CLAUDE.md, GEMINI.md, and ANTIGRAVITY.md adapt to `noob` level + honesty rule + Zoom-In
    for fname in ("CLAUDE.md", "GEMINI.md", "ANTIGRAVITY.md"):
        text = (home / "generated" / fname).read_text(encoding="utf-8")
        assert DEFAULT_CORE_INSTRUCTION in text
        assert "Communication level `noob`" in text
        assert "vanilla level noob|normal|pro" in text
        assert "3-Step Zoom-In" in text


class InterruptAfterStepPrompter(NonInteractivePrompter):
    """Raises KeyboardInterrupt on a chosen step to test SQLite checkpoint resume."""

    def __init__(self, fail_on_step: str):
        super().__init__()
        self.fail_on_step = fail_on_step

    def ask_text(self, label: str, default: str = "", *, step: str = "", secret: bool = False) -> str:
        if step == self.fail_on_step:
            raise KeyboardInterrupt("Simulated terminal exit")
        return super().ask_text(label, default, step=step, secret=secret)


def test_onboarding_resumes_from_sqlite_checkpoint_after_phase1(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "repo"
    proj.mkdir()

    # First run completes all 3 Phase-1 non-agentic steps, then interrupts at Step 4 (welcome_and_overview)
    p1 = InterruptAfterStepPrompter(fail_on_step="welcome_and_overview")
    with pytest.raises(KeyboardInterrupt):
        run_onboarding(home=home, prompter=p1, project_path_default=proj, thread_id="resume-test")

    con = sqlite3.connect(str(home / "onboarding.sqlite"))
    try:
        saver = SqliteSaver(con)
        compiled = build_onboarding_graph(NonInteractivePrompter(), home=home, checkpointer=saver)
        snap = compiled.get_state({"configurable": {"thread_id": "resume-test"}})
        done_so_far = snap.values.get("completed_steps", [])
        assert tuple(done_so_far) == PHASE1_NON_AGENTIC_STEPS
    finally:
        con.close()

    # Second run resumes at Step 4 and completes Steps 4..14 without skipping or repeating Phase 1
    final_state = run_onboarding(
        home=home, prompter=NonInteractivePrompter(), project_path_default=proj, thread_id="resume-test"
    )
    assert validate_all_steps_completed(final_state) == []
    assert tuple(final_state["completed_steps"]) == ONBOARDING_STEPS


class LaneEditingPrompter(NonInteractivePrompter):
    """Exercises adding and removing lanes interactively during Step 10."""

    def __init__(self) -> None:
        super().__init__()
        self._lane_actions = iter(["add", "remove", "accept"])

    def ask_choice(self, label: str, choices: list[str], default: str, *, step: str = "") -> str:
        if step == "configure_lanes" and label == "Lanes action":
            return next(self._lane_actions)
        if step == "configure_lanes" and label == "Which lane to remove?":
            return "primary" if "primary" in choices else choices[0]
        return super().ask_choice(label, choices, default, step=step)

    def ask_text(self, label: str, default: str = "", *, step: str = "", secret: bool = False) -> str:
        if step == "configure_lanes" and label.startswith("New lane name"):
            return "mobile"
        return super().ask_text(label, default, step=step, secret=secret)


def test_onboarding_allows_adding_and_removing_lanes(tmp_path: Path) -> None:
    home = tmp_path / "vanilla-home"
    proj = tmp_path / "app"
    proj.mkdir()
    state: dict[str, Any] = run_onboarding(home=home, prompter=LaneEditingPrompter(), project_path_default=proj)
    lane_names = [ln["name"] for ln in state["lanes"]]
    assert "mobile" in lane_names
    assert "primary" not in lane_names


def test_cli_level_switching_and_auth_key_storage(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "app"
    proj.mkdir()
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")

    assert runner.invoke(app, ["onboard", "--yes", "--project", str(proj), "--no-ai"]).exit_code == 0

    # Switch noob -> pro anytime and verify generated instructions update immediately
    r_noob = runner.invoke(app, ["level", "noob"])
    assert r_noob.exit_code == 0 and "noob" in r_noob.output
    assert "Communication level `noob`" in (home / "generated" / "CLAUDE.md").read_text(encoding="utf-8")

    r_pro = runner.invoke(app, ["level", "pro"])
    assert r_pro.exit_code == 0 and "pro" in r_pro.output
    assert "Communication level `pro`" in (home / "generated" / "CLAUDE.md").read_text(encoding="utf-8")

    # Add second provider key privately in ~/.vanilla/.env via `vanilla auth`
    r_auth = runner.invoke(app, ["auth", "gemini", "--api-key", "test-fake-gemini-key-123"])
    assert r_auth.exit_code == 0
    assert (home / ".env").exists()
    assert "GEMINI_API_KEY=test-fake-gemini-key-123" in (home / ".env").read_text(encoding="utf-8")
    assert runner.invoke(app, ["auth"]).exit_code == 0
