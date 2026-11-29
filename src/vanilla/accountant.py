"""The Accountant — Vanilla's fourth pillar alongside the Librarian, Researcher, and Coordinator.

Tracks:
  - Fixed monthly subscriptions (Claude, Gemini, GitHub, cloud, etc.)
  - Weekly subscription allowance snapshots (Claude / Gemini — clearly distinguishing measured vs user-reported)
  - GitHub Actions minutes (hosted vs self-hosted, free-tier vs overage cost)
  - AI token usage from `metrics.sqlite` (and optional API pay-per-token cost when configured)
  - Logged variable/one-off expenses
  - Monthly budget, current month's spend to date, remaining budget, and projected month-end spend

Runs as Step 3 of the weekly routine (right after the Researcher, feeding into the Coordinator Site Check).
"""

from __future__ import annotations

import calendar
import json
import os
import re
import sqlite3
import subprocess
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.metrics import connect_metrics, metrics_db_path


def accounting_db_path(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "accounting.sqlite"


def connect_accounting(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or accounting_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            month TEXT NOT NULL,           -- YYYY-MM
            category TEXT NOT NULL,        -- 'subscription' | 'api' | 'ci' | 'cloud' | 'other'
            provider TEXT NOT NULL,
            description TEXT NOT NULL,
            amount REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD'
        );
        CREATE INDEX IF NOT EXISTS idx_expenses_month ON expenses(month);

        CREATE TABLE IF NOT EXISTS allowance_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            provider TEXT NOT NULL,        -- 'claude' | 'gemini' | ...
            used_pct REAL NOT NULL,        -- 0..100
            note TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_allowance_provider ON allowance_snapshots(provider, ts);

        CREATE TABLE IF NOT EXISTS actions_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            month TEXT NOT NULL,
            repo TEXT NOT NULL,
            hosted_minutes REAL NOT NULL DEFAULT 0,
            self_hosted_minutes REAL NOT NULL DEFAULT 0,
            run_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_actions_month ON actions_usage(month);
        """
    )
    return con


def log_expense(
    *,
    amount: float,
    description: str,
    provider: str = "other",
    category: str = "other",
    currency: str = "USD",
    month: str | None = None,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    dt = now or datetime.now(UTC)
    target_month = month or dt.strftime("%Y-%m")
    con = connect_accounting(db_path)
    try:
        cur = con.execute(
            """
            INSERT INTO expenses(ts, month, category, provider, description, amount, currency)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (dt.isoformat(timespec="seconds"), target_month, category, provider, description, round(amount, 4), currency),
        )
        con.commit()
        row = con.execute("SELECT * FROM expenses WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        con.close()


def log_allowance(
    *,
    provider: str,
    used_pct: float,
    note: str = "",
    db_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not (0.0 <= used_pct <= 100.0):
        raise ValueError("used_pct must be between 0 and 100.")
    dt = now or datetime.now(UTC)
    con = connect_accounting(db_path)
    try:
        cur = con.execute(
            "INSERT INTO allowance_snapshots(ts, provider, used_pct, note) VALUES (?, ?, ?, ?)",
            (dt.isoformat(timespec="seconds"), provider.lower(), round(used_pct, 1), note),
        )
        con.commit()
        row = con.execute("SELECT * FROM allowance_snapshots WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        con.close()


def record_actions_usage(
    *,
    repo: str,
    hosted_minutes: float,
    self_hosted_minutes: float = 0.0,
    run_count: int = 0,
    month: str | None = None,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    dt = now or datetime.now(UTC)
    target_month = month or dt.strftime("%Y-%m")
    con = connect_accounting(db_path)
    try:
        cur = con.execute(
            """
            INSERT INTO actions_usage(ts, month, repo, hosted_minutes, self_hosted_minutes, run_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                dt.isoformat(timespec="seconds"),
                target_month,
                repo,
                round(hosted_minutes, 2),
                round(self_hosted_minutes, 2),
                run_count,
            ),
        )
        con.commit()
        row = con.execute("SELECT * FROM actions_usage WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        con.close()


def _extract_slug(remote: str) -> str:
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", remote or "")
    return m.group(1) if m else ""


def collect_github_actions_minutes(
    cfg: VanillaConfig,
    *,
    month: str | None = None,
    skip_gh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only collection of current month's GitHub Actions run minutes via `gh`."""
    dt = now or datetime.now(UTC)
    target_month = month or dt.strftime("%Y-%m")
    if skip_gh or os.environ.get("VANILLA_SKIP_GH") == "1" or not cfg.project:
        return {
            "measured": False,
            "month": target_month,
            "hosted_minutes": 0.0,
            "self_hosted_minutes": 0.0,
            "run_count": 0,
            "note": "Skipped or no GitHub repository configured.",
        }
    slug = _extract_slug(cfg.project.remote)
    if not slug:
        return {
            "measured": False,
            "month": target_month,
            "hosted_minutes": 0.0,
            "self_hosted_minutes": 0.0,
            "run_count": 0,
            "note": "Project has no GitHub remote URL.",
        }
    try:
        proc = subprocess.run(
            [
                "gh",
                "run",
                "list",
                "--repo",
                slug,
                "--limit",
                "300",
                "--json",
                "createdAt,startedAt,updatedAt,conclusion",
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "measured": False,
            "month": target_month,
            "hosted_minutes": 0.0,
            "self_hosted_minutes": 0.0,
            "run_count": 0,
            "note": "Could not reach GitHub CLI (`gh`).",
        }
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "measured": False,
            "month": target_month,
            "hosted_minutes": 0.0,
            "self_hosted_minutes": 0.0,
            "run_count": 0,
            "note": "GitHub Actions runs could not be listed (check `gh auth status`).",
        }

    total_min = 0.0
    runs = 0
    for item in json.loads(proc.stdout):
        created = item.get("startedAt") or item.get("createdAt") or ""
        updated = item.get("updatedAt") or ""
        if not created.startswith(target_month):
            continue
        try:
            t_start = datetime.fromisoformat(created.replace("Z", "+00:00"))
            t_end = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            mins = max(0.0, (t_end - t_start).total_seconds() / 60.0)
        except ValueError:
            continue
        total_min += mins
        runs += 1

    if cfg.accountant.self_hosted_runners:
        return {
            "measured": True,
            "month": target_month,
            "repo": slug,
            "hosted_minutes": 0.0,
            "self_hosted_minutes": round(total_min, 1),
            "run_count": runs,
            "note": "Configured as self-hosted runners ($0/min billed by GitHub).",
        }
    return {
        "measured": True,
        "month": target_month,
        "repo": slug,
        "hosted_minutes": round(total_min, 1),
        "self_hosted_minutes": 0.0,
        "run_count": runs,
        "note": "Measured from GitHub Actions run timestamps.",
    }


def _month_token_stats(month: str, m_db: Path) -> dict[str, Any]:
    """Read exact measured run & token totals for YYYY-MM from `metrics.sqlite`."""
    if not m_db.exists():
        return {"runs": 0, "output_tokens": 0, "by_agent": {}}
    con = connect_metrics(m_db)
    try:
        rows = con.execute(
            "SELECT agent, model, COUNT(*) AS runs, COALESCE(SUM(output_tokens), 0) AS out_toks, "
            "COALESCE(SUM(duration_sec), 0) AS dur_sec "
            "FROM runs WHERE substr(ts, 1, 7) = ? GROUP BY agent, model",
            (month,),
        ).fetchall()
    finally:
        con.close()

    by_agent: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"runs": 0, "output_tokens": 0, "minutes": 0.0}
    )
    total_runs = 0
    total_out = 0
    for r in rows:
        ag = r["agent"]
        by_agent[ag]["runs"] += int(r["runs"])
        by_agent[ag]["output_tokens"] += int(r["out_toks"])
        by_agent[ag]["minutes"] = round(by_agent[ag]["minutes"] + float(r["dur_sec"]) / 60.0, 1)
        total_runs += int(r["runs"])
        total_out += int(r["out_toks"])

    return {"runs": total_runs, "output_tokens": total_out, "by_agent": dict(by_agent)}


def build_accounting_summary(
    cfg: VanillaConfig,
    *,
    month: str | None = None,
    skip_gh: bool = False,
    home: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute exact monthly accounting summary: budget, fixed + variable spend, Actions minutes, tokens, projection."""
    dt = now or datetime.now(UTC)
    target_month = month or dt.strftime("%Y-%m")
    resolved_home = home or vanilla_home()
    a_db = accounting_db_path(resolved_home)
    m_db = metrics_db_path(resolved_home)
    acct = cfg.accountant

    con = connect_accounting(a_db)
    try:
        exp_rows = con.execute(
            "SELECT * FROM expenses WHERE month = ? ORDER BY ts", (target_month,)
        ).fetchall()
        allow_rows = con.execute(
            """
            SELECT a.* FROM allowance_snapshots a
            INNER JOIN (
                SELECT provider, MAX(id) AS max_id FROM allowance_snapshots GROUP BY provider
            ) latest ON a.id = latest.max_id
            ORDER BY a.provider
            """
        ).fetchall()
        stored_actions = con.execute(
            "SELECT * FROM actions_usage WHERE month = ? ORDER BY id DESC LIMIT 1", (target_month,)
        ).fetchone()
    finally:
        con.close()

    # GitHub Actions minutes: live if allowed, else latest recorded snapshot for this month
    actions = collect_github_actions_minutes(cfg, month=target_month, skip_gh=skip_gh, now=dt)
    if actions["measured"]:
        record_actions_usage(
            repo=actions.get("repo", ""),
            hosted_minutes=actions["hosted_minutes"],
            self_hosted_minutes=actions["self_hosted_minutes"],
            run_count=actions["run_count"],
            month=target_month,
            db_path=a_db,
            now=dt,
        )
    elif stored_actions:
        actions = {
            "measured": True,
            "month": target_month,
            "repo": stored_actions["repo"],
            "hosted_minutes": float(stored_actions["hosted_minutes"]),
            "self_hosted_minutes": float(stored_actions["self_hosted_minutes"]),
            "run_count": int(stored_actions["run_count"]),
            "note": f"Latest recorded snapshot ({stored_actions['ts']}).",
        }

    # Exact Actions overage calculation
    billable_overage_min = max(0.0, actions["hosted_minutes"] - acct.github_included_actions_minutes)
    actions_overage_cost = round(billable_overage_min * acct.github_overage_rate_per_min, 2)

    # Token usage & optional API marginal cost
    tokens = _month_token_stats(target_month, m_db)
    api_estimated_cost = 0.0
    for ag, stats in tokens["by_agent"].items():
        out_rate = acct.api_output_rate_per_1m.get(ag, 0.0)
        if out_rate > 0 and stats["output_tokens"] > 0:
            api_estimated_cost += (stats["output_tokens"] / 1_000_000.0) * out_rate
    api_estimated_cost = round(api_estimated_cost, 2)

    fixed_subs = acct.fixed_monthly_total()
    logged_expenses = round(sum(float(r["amount"]) for r in exp_rows), 2)
    variable_to_date = round(logged_expenses + actions_overage_cost + api_estimated_cost, 2)
    current_spend = round(fixed_subs + variable_to_date, 2)

    # Linear month-end pace projection for variable spend (exact calendar days in target_month)
    y_str, m_str = target_month.split("-")
    days_in_month = calendar.monthrange(int(y_str), int(m_str))[1]
    if target_month == dt.strftime("%Y-%m"):
        days_elapsed = max(1, dt.day)
    else:
        days_elapsed = days_in_month
    projected_variable = round(variable_to_date * (days_in_month / days_elapsed), 2)
    estimated_month_end = round(fixed_subs + projected_variable, 2)

    budget = round(acct.monthly_budget, 2)
    remaining = round(budget - current_spend, 2)
    used_pct = round((current_spend / budget) * 100.0, 1) if budget > 0 else 0.0
    projected_pct = round((estimated_month_end / budget) * 100.0, 1) if budget > 0 else 0.0

    if budget <= 0:
        budget_status = "NO BUDGET SET"
    elif current_spend > budget:
        budget_status = "OVER BUDGET"
    elif estimated_month_end > budget or (current_spend / budget) >= acct.warn_at_pct:
        budget_status = "APPROACHING LIMIT"
    else:
        budget_status = "ON TRACK"

    return {
        "month": target_month,
        "currency": acct.currency,
        "days_elapsed": days_elapsed,
        "days_in_month": days_in_month,
        "monthly_budget": budget,
        "budget_status": budget_status,
        "fixed_subscriptions_total": fixed_subs,
        "subscriptions": [s.model_dump() for s in acct.subscriptions if s.active],
        "logged_expenses_total": logged_expenses,
        "logged_expenses": [dict(r) for r in exp_rows],
        "actions": {
            **actions,
            "included_minutes": acct.github_included_actions_minutes,
            "billable_overage_minutes": round(billable_overage_min, 1),
            "overage_cost": actions_overage_cost,
        },
        "tokens": {
            **tokens,
            "estimated_api_cost": api_estimated_cost,
        },
        "current_month_spend": current_spend,
        "remaining_budget": remaining,
        "budget_used_pct": used_pct,
        "estimated_month_end_spend": estimated_month_end,
        "projected_budget_pct": projected_pct,
        "weekly_allowances": [dict(r) for r in allow_rows],
    }


def render_accounting_markdown(summary: dict[str, Any]) -> str:
    """Format a concise, plain-language accounting brief."""
    cur = summary["currency"]
    act = summary["actions"]
    toks = summary["tokens"]
    lines = [
        f"# Accounting Report — {summary['month']} ({summary['budget_status']})",
        "",
        "## 1. Monthly Budget & Spend",
        f"- **Monthly budget:** {cur} {summary['monthly_budget']:,.2f}",
        f"- **Current month spend (day {summary['days_elapsed']}/{summary['days_in_month']}):** "
        f"{cur} {summary['current_month_spend']:,.2f} ({summary['budget_used_pct']}% of budget; remaining {cur} {summary['remaining_budget']:,.2f})",
        f"- **Estimated month-end total:** {cur} {summary['estimated_month_end_spend']:,.2f} ({summary['projected_budget_pct']}% of budget)",
        f"  - Fixed subscriptions: {cur} {summary['fixed_subscriptions_total']:,.2f}",
        f"  - Logged variable expenses: {cur} {summary['logged_expenses_total']:,.2f}",
        f"  - GitHub Actions overage: {cur} {act['overage_cost']:,.2f}",
        f"  - Estimated API token cost: {cur} {toks['estimated_api_cost']:,.2f}",
        "",
        "## 2. Active Subscriptions & Weekly Allowances",
    ]
    if summary["subscriptions"]:
        for s in summary["subscriptions"]:
            note = f" — {s['weekly_allowance_note']}" if s.get("weekly_allowance_note") else ""
            lines.append(f"- **{s['name']}** (`{s['provider']}`): {cur} {s['monthly_cost']:,.2f}/mo{note}")
    else:
        lines.append("- No subscriptions recorded yet (add with `vanilla account add-subscription`).")

    if summary["weekly_allowances"]:
        lines.append("")
        lines.append("Latest weekly allowance readings (user-reported):")
        for al in summary["weekly_allowances"]:
            note = f" ({al['note']})" if al.get("note") else ""
            lines.append(f"- **{al['provider']}**: {al['used_pct']}% used as of {al['ts']}{note}")
    else:
        lines.append(
            "- Weekly allowance %: not reported yet (providers do not expose allowance % locally; "
            "log yours anytime with `vanilla account log-allowance claude <pct>`)."
        )

    lines += [
        "",
        "## 3. GitHub Actions Minutes",
        f"- Measured: {'yes' if act['measured'] else 'no'} ({act['note']})",
        f"- Hosted minutes: **{act['hosted_minutes']:.1f}** / {act['included_minutes']:,} included "
        f"(overage: {act['billable_overage_minutes']:.1f} min -> {cur} {act['overage_cost']:,.2f})",
        f"- Self-hosted minutes: **{act['self_hosted_minutes']:.1f}** ($0 billed) across {act['run_count']} run(s)",
        "",
        "## 4. AI Token & Lane Usage (Measured This Month)",
        f"- Total lane runs: **{toks['runs']}** | Measured output tokens: **{toks['output_tokens']:,}**",
    ]
    for ag, st in sorted(toks["by_agent"].items()):
        lines.append(
            f"- `{ag}`: {st['runs']} run(s), {st['minutes']} min total, {st['output_tokens']:,} output tokens"
        )
    if not toks["by_agent"]:
        lines.append("- No lane runs recorded this month yet.")

    return "\n".join(lines) + "\n"
