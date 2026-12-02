"""Fast offline tests for Studio Home Page, Coordinator OpenSpec inbox, dynamic skills, and 20%-40% context rotation."""

from __future__ import annotations

import asyncio
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import AgentName, ProjectConfig, ProjectType, VanillaConfig
from vanilla.context_manager import (
    MAX_CAPSULE_LINES,
    evaluate_context_load,
    latest_capsule,
    save_handoff_capsule,
)
from vanilla.mcp_server import build_mcp_server
from vanilla.researcher import SearchHit
from vanilla.skills_manager import (
    route_skills_for_task,
    search_skill_marketplaces,
)
from vanilla.studio import (
    create_openspec_handoff,
    draft_cloud_handoff_note,
    list_coordinator_inbox,
    notes_model_for,
    start_studio,
    update_inbox_ticket,
)

runner = CliRunner()


def test_dynamic_skill_router_always_loads_software_engineer_and_caps_dynamic() -> None:
    ui_skills = [s.name for s in route_skills_for_task("fix modal dialog popover dark mode css")]
    assert ui_skills[0] == "software-engineer"
    assert "modern-web-guidance" in ui_skills
    assert len(ui_skills) <= 3  # 1 always-loaded + at most 2 dynamic

    pr_skills = [s.name for s in route_skills_for_task("simplify diff and code review before pull request")]
    assert pr_skills[0] == "software-engineer"
    assert "pr-quality-gate" in pr_skills

    ops_skills = [s.name for s in route_skills_for_task("set up sentry and resend dns domain")]
    assert ops_skills[0] == "software-engineer"
    assert "production-ops" in ops_skills


def test_marketplace_search_queries_anthropic_and_google_offline(tmp_path: Path) -> None:
    class _FakeProv:
        name = "google"

        def search(self, query: str, limit: int = 5) -> list[SearchHit]:
            if "anthropics" in query:
                return [
                    SearchHit(
                        "Anthropic SQL Skill",
                        "https://github.com/anthropics/claude-plugins-official/sql",
                        "Official Claude Code SQL skill",
                        "google",
                        query,
                    )
                ]
            return [
                SearchHit(
                    "Gemini SQL Extension",
                    "https://github.com/google-gemini/extensions/sql",
                    "Official Gemini CLI SQL skill",
                    "google",
                    query,
                )
            ]

    fake = {"google": _FakeProv(), "stackoverflow": _FakeProv(), "github": _FakeProv()}
    res = search_skill_marketplaces("postgres sql", providers=fake, home=tmp_path)
    assert len(res["anthropic_marketplace"]) >= 1
    assert len(res["google_marketplace"]) >= 1


def test_context_sweet_spot_and_seamless_capsule_rotation(tmp_path: Path) -> None:
    cfg = VanillaConfig(onboarded=True)

    st_fresh = evaluate_context_load(cfg, 100_000, model_key="claude")
    assert st_fresh.zone == "fresh" and not st_fresh.should_rotate

    st_sweet = evaluate_context_load(cfg, 300_000, model_key="claude")
    assert st_sweet.zone == "sweet_spot" and not st_sweet.should_rotate

    st_soon = evaluate_context_load(cfg, 410_000, model_key="claude")
    assert st_soon.zone == "rotate_soon" and st_soon.should_rotate

    st_now = evaluate_context_load(cfg, 460_000, model_key="claude")
    assert st_now.zone == "rotate_now" and st_now.should_rotate

    cap = save_handoff_capsule(
        role="studio",
        goal="Design dark mode toggle",
        decisions=["Use CSS color-scheme", "Keep toggle in top bar"],
        next_step="Compile OpenSpec proposal and hand off to Coordinator",
        active_skills=["software-engineer", "modern-web-guidance"],
        home=tmp_path,
    )
    assert cap.exists()
    assert len(cap.read_text(encoding="utf-8").splitlines()) <= MAX_CAPSULE_LINES
    assert latest_capsule("studio", home=tmp_path) is not None


def test_studio_openspec_handoff_to_coordinator_inbox_and_cli_mcp(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "app"
    repo.mkdir()
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.GROWTH),
    )

    ticket = create_openspec_handoff(
        cfg,
        slug="dark-mode",
        title="Dark Mode Toggle",
        summary="Allow users to toggle light and dark theme with zero flash.",
        tasks=["Add theme store and CSS tokens", "Add toggle button and Playwright test"],
        write_to_repo=True,
        home=home,
    )
    assert (repo / "openspec" / "changes" / "dark-mode" / "proposal.md").exists()
    assert (repo / "openspec" / "changes" / "dark-mode" / "tasks.md").exists()
    assert len(list_coordinator_inbox(status="pending", home=home)) == 1

    updated = update_inbox_ticket(ticket["id"], "queued", home=home)
    assert updated["status"] == "queued"

    rc, cmd = start_studio(cfg, dry_run=True, home=home)
    assert rc == 0 and cmd

    # CLI & MCP integration
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    assert runner.invoke(app, ["onboard", "--yes", "--project", str(repo), "--no-ai"]).exit_code == 0
    assert runner.invoke(app, ["home", "--dry-run"]).exit_code == 0
    assert runner.invoke(app, ["skills", "list"]).exit_code == 0
    r_route = runner.invoke(app, ["skills", "route", "build form css popover"])
    assert r_route.exit_code == 0 and "modern-web-guidance" in r_route.output
    r_ctx = runner.invoke(app, ["context", "check", "--tokens", "460000"])
    assert r_ctx.exit_code == 0 and "rotate_now" in r_ctx.output
    assert runner.invoke(
        app, ["context", "rotate", "studio", "--goal", "Build login", "--next", "Write OpenSpec"]
    ).exit_code == 0
    assert runner.invoke(
        app, ["studio", "handoff", "login", "User Login", "--summary", "Email magic link", "--task", "Add route"]
    ).exit_code == 0
    assert runner.invoke(app, ["coordinator", "inbox"]).exit_code == 0

    mcp = build_mcp_server(home=home)

    async def _check() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert {
            "skills_route",
            "skills_search_marketplaces",
            "context_check",
            "context_save_capsule",
            "studio_handoff_to_coordinator",
            "studio_draft_handoff_note",
            "coordinator_inbox",
        } <= names
        res = await mcp.call_tool("context_check", {"tokens_used": 300000})
        assert "sweet_spot" in str(res)

    asyncio.run(_check())


def test_studio_uses_sonnet_by_default_for_notes_and_sessions(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.GROWTH),
    )

    assert notes_model_for(cfg, AgentName.CLAUDE) == "sonnet"
    assert notes_model_for(cfg, AgentName.GEMINI) == "gemini-2.5-flash"

    rc, cmd = start_studio(cfg, dry_run=True, home=home)
    assert rc == 0
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "sonnet"

    rc_override, cmd_override = start_studio(cfg, model_override="opus", dry_run=True, home=home)
    assert rc_override == 0
    assert cmd_override[cmd_override.index("--model") + 1] == "opus"

    # Respects test safety guard when no ask_fn is injected
    skipped = draft_cloud_handoff_note(cfg, title="Test", notes="We agreed on a simple login.")
    assert skipped["ok"] is False and "VANILLA_SKIP_CLOUD_NOTES" in skipped["reason"]

    # Clean JSON draft via Sonnet
    seen_models: list[str] = []

    def fake_ask(prompt: str, model: str) -> str:
        seen_models.append(model)
        assert "<studio_notes>" in prompt
        return (
            '```json\n'
            '{"summary": "Add simple email login.", "tasks": ["Create login form", "Add session cookie"], '
            '"non_goals": ["No social OAuth yet"]}\n'
            '```'
        )

    drafted = draft_cloud_handoff_note(cfg, title="Email Login", notes="Use email magic link.", ask_fn=fake_ask)
    assert drafted["ok"] is True
    assert drafted["model"] == "sonnet"
    assert seen_models == ["sonnet"]
    assert drafted["tasks"] == ["Create login form", "Add session cookie"]

    # Bad reply fails gracefully
    bad = draft_cloud_handoff_note(cfg, title="Bad", notes="Notes.", ask_fn=lambda _p, _m: "not json")
    assert bad["ok"] is False

    # CLI `vanilla studio model` shows and updates the configured model
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    assert runner.invoke(app, ["onboard", "--yes", "--project", str(repo), "--no-ai"]).exit_code == 0
    r_show = runner.invoke(app, ["studio", "model"])
    assert r_show.exit_code == 0 and "sonnet" in r_show.output
    r_set = runner.invoke(app, ["studio", "model", "claude-sonnet-4-5"])
    assert r_set.exit_code == 0 and "claude-sonnet-4-5" in r_set.output
    r_show2 = runner.invoke(app, ["studio", "model"])
    assert r_show2.exit_code == 0 and "claude-sonnet-4-5" in r_show2.output
