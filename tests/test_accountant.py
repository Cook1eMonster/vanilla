"""Fast offline unit tests for the Accountant, GitHub/CI-CD onboarding step, and 4-step weekly routine."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from typer.testing import CliRunner

from vanilla.accountant import (
    accounting_db_path,
    build_accounting_summary,
    log_allowance,
    log_expense,
    record_actions_usage,
    render_accounting_markdown,
)
from vanilla.cli import app
from vanilla.config import (
    AccountantConfig,
    ProjectConfig,
    ProjectType,
    SubscriptionEntry,
    VanillaConfig,
)
from vanilla.mcp_server import build_mcp_server
from vanilla.metrics import metrics_db_path, record_run
from vanilla.onboarding.explainer import answer_onboarding_question, lookup_concept
from vanilla.routines import run_weekly_accountant
from vanilla.templates import render_github_ci_workflow

runner = CliRunner()


def test_accountant_monthly_budget_overage_tokens_and_projection(tmp_path: Path) -> None:
    home = tmp_path / "home"
    a_db = accounting_db_path(home)
    m_db = metrics_db_path(home)

    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(tmp_path), project_type=ProjectType.GROWTH),
        accountant=AccountantConfig(
            currency="EUR",
            monthly_budget=200.0,
            subscriptions=[
                SubscriptionEntry(name="Claude Max", provider="claude", monthly_cost=100.0),
                SubscriptionEntry(name="Gemini Pro", provider="gemini", monthly_cost=20.0),
            ],
            github_included_actions_minutes=2000,
            github_overage_rate_per_min=0.008,
            api_output_rate_per_1m={"gemini": 10.0},
        ),
    )

    fixed_now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)  # Day 15 of 30 (exact half month!)
    log_expense(
        amount=15.0,
        description="Cloud Postgres staging",
        provider="gcp",
        category="cloud",
        currency="EUR",
        db_path=a_db,
        now=fixed_now,
    )
    log_allowance(provider="claude", used_pct=62.5, note="resets Monday", db_path=a_db, now=fixed_now)
    record_actions_usage(
        repo="org/demo",
        hosted_minutes=2500.0,  # 500 min over 2000 free -> 500 * 0.008 = 4.00
        self_hosted_minutes=400.0,
        run_count=42,
        db_path=a_db,
        now=fixed_now,
    )
    record_run(
        lane="primary",
        item="A1",
        agent="gemini",
        status="success",
        duration_sec=600,
        output_tokens=500_000,  # 0.5M * 10.0 = 5.00
        db_path=m_db,
        ts=fixed_now.isoformat(timespec="seconds"),
    )

    summary = build_accounting_summary(cfg, skip_gh=True, home=home, now=fixed_now)
    assert summary["fixed_subscriptions_total"] == 120.0
    assert summary["logged_expenses_total"] == 15.0
    assert summary["actions"]["billable_overage_minutes"] == 500.0
    assert summary["actions"]["overage_cost"] == 4.0
    assert summary["tokens"]["estimated_api_cost"] == 5.0
    # Variable to date = 15 + 4 + 5 = 24.0 -> Current spend = 120 + 24 = 144.0
    assert summary["current_month_spend"] == 144.0
    # Halfway through 30-day month -> projected variable = 48.0 -> estimated month-end = 168.0
    assert summary["estimated_month_end_spend"] == 168.0
    assert summary["budget_status"] == "ON TRACK"
    assert summary["weekly_allowances"][0]["used_pct"] == 62.5

    md = render_accounting_markdown(summary)
    assert "EUR 144.00" in md
    assert "EUR 168.00" in md
    assert "62.5% used" in md

    brief_path = run_weekly_accountant(cfg, skip_gh=True, home=home)
    assert brief_path.exists()


def test_concept_glossary_and_starter_ci_workflow() -> None:
    assert "Continuous Integration" in (lookup_concept("what is ci/cd?") or "")
    ans = answer_onboarding_question("setup_github_and_cicd", "what is github?", allow_llm=False)
    assert "Pull Request" in ans

    ci_yml = render_github_ci_workflow(["python", "typescript"], default_branch="prototype")
    assert "branches: [prototype]" in ci_yml
    assert "python-checks:" in ci_yml
    assert "node-checks:" in ci_yml


def test_cli_account_and_mcp_accounting_tools(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "app"
    proj.mkdir()
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.setenv("VANILLA_SKIP_AUDIT", "1")

    assert runner.invoke(app, ["onboard", "--yes", "--project", str(proj), "--no-ai"]).exit_code == 0
    assert runner.invoke(app, ["account", "set-budget", "250", "--currency", "EUR"]).exit_code == 0
    assert runner.invoke(app, ["account", "add-subscription", "Claude Max", "100", "-p", "claude"]).exit_code == 0
    assert runner.invoke(app, ["account", "log-expense", "12.5", "API burst", "-p", "anthropic", "-c", "api"]).exit_code == 0
    assert runner.invoke(app, ["account", "log-allowance", "claude", "45", "-n", "mid-week"]).exit_code == 0

    r_rep = runner.invoke(app, ["account", "report", "--skip-gh"])
    assert r_rep.exit_code == 0
    assert "EUR 250.00" in r_rep.output
    assert "45.0% used" in r_rep.output

    # MCP accounting tools
    mcp = build_mcp_server(home=home)

    async def _check() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert {"accounting_report", "accounting_log_expense", "accounting_log_allowance"} <= names
        rep = await mcp.call_tool("accounting_report", {"skip_gh": True})
        assert "EUR 250.00" in str(rep)

    asyncio.run(_check())
