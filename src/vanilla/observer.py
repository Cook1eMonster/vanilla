"""Workflow Observer & Improvement Ledger.

1. Lets the user submit improvement requests anytime (CLI or MCP tool).
2. Observes light workflow metrics over time to spot bottlenecks, mis-sized tasks,
   model/effort mismatches, rate limits, or search friction, and proposes concrete
   evidence-backed improvements for the user to accept or dismiss.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.config import ProjectType, VanillaConfig, vanilla_home
from vanilla.metrics import SEARCH_TOOLS, metrics_db_path, summarize_metrics


def ledger_db_path(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "improvements.sqlite"


def connect_ledger(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or ledger_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS improvements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source TEXT NOT NULL,          -- 'user' | 'observer'
            category TEXT NOT NULL,        -- 'workflow' | 'sizing' | 'model' | 'search' | 'tools' | 'lanes'
            fingerprint TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '',
            recommendation TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'requested', -- 'requested' | 'proposed' | 'accepted' | 'applied' | 'dismissed'
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_imp_status ON improvements(status);
        """
    )
    return con


def add_improvement(
    *,
    title: str,
    description: str,
    source: str = "user",
    category: str = "workflow",
    evidence: str = "",
    recommendation: str = "",
    fingerprint: str = "",
    status: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat(timespec="seconds")
    final_status = status or ("proposed" if source == "observer" else "requested")
    con = connect_ledger(db_path)
    try:
        if fingerprint:
            existing = con.execute(
                "SELECT * FROM improvements WHERE fingerprint = ? AND status IN ('proposed', 'requested', 'accepted')",
                (fingerprint,),
            ).fetchone()
            if existing:
                return dict(existing)
        cur = con.execute(
            """
            INSERT INTO improvements(
                created_at, updated_at, source, category, fingerprint,
                title, description, evidence, recommendation, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (now, now, source, category, fingerprint, title, description, evidence, recommendation, final_status),
        )
        con.commit()
        row = con.execute("SELECT * FROM improvements WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        con.close()


def list_improvements(
    *,
    status: str | None = None,
    source: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    con = connect_ledger(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if source:
            clauses.append("source = ?")
            params.append(source)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = con.execute(f"SELECT * FROM improvements {where} ORDER BY id DESC", params).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def update_improvement_status(
    item_id: int,
    status: str,
    *,
    notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    allowed = {"requested", "proposed", "accepted", "applied", "dismissed"}
    if status not in allowed:
        raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(sorted(allowed))}")
    con = connect_ledger(db_path)
    try:
        row = con.execute("SELECT * FROM improvements WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise KeyError(f"Improvement #{item_id} not found.")
        now = datetime.now(UTC).isoformat(timespec="seconds")
        merged_notes = f"{row['notes']}\n{notes}".strip() if notes else row["notes"]
        con.execute(
            "UPDATE improvements SET status = ?, updated_at = ?, notes = ? WHERE id = ?",
            (status, now, merged_notes, item_id),
        )
        con.commit()
        updated = con.execute("SELECT * FROM improvements WHERE id = ?", (item_id,)).fetchone()
        return dict(updated)
    finally:
        con.close()


def observe_workflow(
    cfg: VanillaConfig,
    *,
    days: int = 14,
    home: Path | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Analyze light metrics over time and produce evidence-backed improvement proposals."""
    m_db = metrics_db_path(home)
    l_db = ledger_db_path(home)
    summary = summarize_metrics(days=days, db_path=m_db)
    findings: list[dict[str, str]] = []

    lo_pct = round(cfg.metrics.context_target_low * 100.0, 1)
    hi_pct = round(cfg.metrics.context_target_high * 100.0, 1)
    flag_pct = round(cfg.metrics.context_flag * 100.0, 1)

    # 1. Context window pressure / compaction (target band: 20%-40%, flag at 45%)
    if summary["compacted_sessions"] > 0 or summary["max_context_pct"] >= flag_pct:
        findings.append(
            {
                "fingerprint": "obs:context-pressure",
                "category": "sizing",
                "title": "Split oversized lane items to stay within the 20%–40% context window target",
                "description": (
                    f"Max context fill reached {summary['max_context_pct']}% (flag is {flag_pct}%) "
                    f"with {summary['compacted_sessions']} compacted session(s) in the last {days} days."
                ),
                "evidence": f"max_context_pct={summary['max_context_pct']}, compacted={summary['compacted_sessions']}",
                "recommendation": f"Carve queue items smaller so fresh lane sessions finish within {lo_pct:.0f}%-{hi_pct:.0f}% of the active model's verified context window.",
            }
        )
    elif summary["total_runs"] >= 5 and 0 < summary["median_context_pct"] < lo_pct:
        findings.append(
            {
                "fingerprint": "obs:context-underfilled",
                "category": "sizing",
                "title": "Lane sessions sit below the 20%–40% target band (room for slightly larger cohesive items)",
                "description": (
                    f"Median context fill was {summary['median_context_pct']}% across {summary['total_runs']} runs "
                    f"(below the {lo_pct:.0f}%–{hi_pct:.0f}% target)."
                ),
                "evidence": f"median_context_pct={summary['median_context_pct']}, total_runs={summary['total_runs']}",
                "recommendation": "Coordinator may combine closely related subtasks into one item to reduce session/PR overhead (never batch unrelated fixes).",
            }
        )

    # 2. Model/effort retry rate vs over-provisioning
    for m in summary["models"]:
        runs = m["runs"]
        retry_rate = m["retry_rate"]
        label = f"{m['agent']}:{m['model']}:{m['effort']}"
        if runs >= 3 and retry_rate >= 0.25:
            findings.append(
                {
                    "fingerprint": f"obs:high-retry:{label}",
                    "category": "model",
                    "title": f"High retry rate on {label}",
                    "description": (
                        f"{m['retries']} of {runs} runs ({retry_rate * 100:.0f}%) needed retries on {label}."
                    ),
                    "evidence": f"runs={runs}, retries={m['retries']}, median_min={m['median_minutes']}",
                    "recommendation": "Step up to a stronger model/effort tier for complex items, or split large queue tasks.",
                }
            )
        elif (
            runs >= 5
            and m["retries"] == 0
            and m["effort"] == "high"
            and 0 < m["median_context_pct"] < 20.0
        ):
            findings.append(
                {
                    "fingerprint": f"obs:overprovisioned:{label}",
                    "category": "model",
                    "title": f"Try lighter model/effort than {label} on simple items",
                    "description": (
                        f"{runs} runs finished with 0 retries and median context {m['median_context_pct']}% on {label}."
                    ),
                    "evidence": f"runs={runs}, retries=0, median_context_pct={m['median_context_pct']}",
                    "recommendation": "Test one effort/model step lighter on low-risk or docs items and watch next week's retry table.",
                }
            )

    # 3. Rate limits
    if summary["rate_limited_runs"] >= 2:
        findings.append(
            {
                "fingerprint": "obs:rate-limits",
                "category": "lanes",
                "title": "Reduce lane contention causing rate limits",
                "description": f"{summary['rate_limited_runs']} runs hit provider rate/usage limits in the last {days} days.",
                "evidence": f"rate_limited_runs={summary['rate_limited_runs']}",
                "recommendation": "Run fewer concurrent lanes, stagger schedules, or increase lane limit_wait_sec.",
            }
        )

    # 4. Librarian search friction (repeated searches or high empty-hit ratio)
    total_searches = sum(
        v["calls"] for tool, v in summary["tools"].items() if tool in SEARCH_TOOLS
    )
    empty_searches = sum(
        v["empty_hits"] for tool, v in summary["tools"].items() if tool in SEARCH_TOOLS
    )
    if total_searches >= 5:
        if summary["repeated_searches"] / total_searches >= 0.25:
            findings.append(
                {
                    "fingerprint": "obs:repeated-searches",
                    "category": "search",
                    "title": "High repeated-search rate suggests Librarian answers miss first try",
                    "description": (
                        f"{summary['repeated_searches']} of {total_searches} searches were followed up within 2 minutes."
                    ),
                    "evidence": f"repeated={summary['repeated_searches']}, total_searches={total_searches}",
                    "recommendation": "Refresh the index, add domain terminology to docs, or tune excerpt length.",
                }
            )
        if empty_searches / total_searches >= 0.25:
            findings.append(
                {
                    "fingerprint": "obs:empty-searches",
                    "category": "search",
                    "title": "Many empty Librarian search answers",
                    "description": f"{empty_searches} of {total_searches} searches returned 0 hits.",
                    "evidence": f"empty_hits={empty_searches}, total_searches={total_searches}",
                    "recommendation": "Check skipped paths and verify the index is refreshed after merges.",
                }
            )

    # 5. Low Librarian usage on non-greenfield repos
    if (
        cfg.project
        and cfg.project.project_type != ProjectType.GREENFIELD
        and cfg.tools.librarian_mode != "disabled"
        and summary["total_runs"] >= 3
        and total_searches == 0
    ):
        findings.append(
            {
                "fingerprint": "obs:librarian-unused",
                "category": "tools",
                "title": "Agents are not calling the Librarian on a non-greenfield project",
                "description": (
                    f"{summary['total_runs']} lane runs occurred in the last {days} days with 0 Librarian searches."
                ),
                "evidence": f"project_type={cfg.project.project_type.value}, total_runs={summary['total_runs']}, searches=0",
                "recommendation": "Verify `vanilla` MCP server is registered in Claude/Gemini settings and Zoom-In rules are present.",
            }
        )

    # 6. Clock & Calculator underuse
    clock_or_calc = sum(
        v["calls"]
        for tool, v in summary["tools"].items()
        if tool in ("clock_now", "clock_diff", "calculate")
    )
    if summary["total_runs"] >= 5 and clock_or_calc == 0 and (cfg.tools.clock_enabled or cfg.tools.calculator_enabled):
        findings.append(
            {
                "fingerprint": "obs:clock-calc-unused",
                "category": "tools",
                "title": "Clock and Calculator MCP tools were never called",
                "description": (
                    f"{summary['total_runs']} runs recorded with 0 calls to clock_now/calculate."
                ),
                "evidence": f"total_runs={summary['total_runs']}, clock_or_calc=0",
                "recommendation": "Check `vanilla doctor` to ensure the Vanilla MCP server is connected to your active AI CLI.",
            }
        )

    persisted: list[dict[str, Any]] = []
    if persist:
        for f in findings:
            persisted.append(
                add_improvement(
                    title=f["title"],
                    description=f["description"],
                    source="observer",
                    category=f["category"],
                    evidence=f["evidence"],
                    recommendation=f["recommendation"],
                    fingerprint=f["fingerprint"],
                    status="proposed",
                    db_path=l_db,
                )
            )

    return {
        "window_days": days,
        "summary": summary,
        "observations": persisted if persist else findings,
    }
