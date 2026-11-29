"""Tests for light metrics, Workflow Observer, Improvement Ledger, Librarian, and MCP server."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from vanilla.config import ProjectConfig, ProjectType, VanillaConfig
from vanilla.mcp_server import build_mcp_server
from vanilla.metrics import (
    metrics_db_path,
    read_claude_session_stats,
    record_run,
    record_tool_call,
    summarize_metrics,
)
from vanilla.observer import (
    add_improvement,
    ledger_db_path,
    list_improvements,
    observe_workflow,
    update_improvement_status,
)
from vanilla.tools.librarian import BuiltinLibrarian


def test_claude_session_deduplicates_request_ids(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    # Same message id repeated 3 times (streaming chunks) — must count once!
    lines = [
        json.dumps({"type": "custom-title", "customTitle": "chain-A1"}),
        json.dumps(
            {
                "timestamp": "2026-11-29T06:00:00Z",
                "message": {
                    "id": "msg_1",
                    "usage": {"input_tokens": 1000, "cache_read_input_tokens": 50000, "output_tokens": 100},
                },
            }
        ),
        json.dumps(
            {
                "timestamp": "2026-11-29T06:00:02Z",
                "message": {
                    "id": "msg_1",
                    "usage": {"input_tokens": 1000, "cache_read_input_tokens": 50000, "output_tokens": 450},
                },
            }
        ),
        json.dumps({"subtype": "compact_boundary"}),
    ]
    session_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    stats = read_claude_session_stats(session_file)
    assert stats["title"] == "chain-A1"
    assert stats["requests"] == 1
    assert stats["output_tokens"] == 450
    assert stats["context_peak"] == 51000
    assert stats["compacted"] is True


def test_metrics_observer_and_improvement_requests(tmp_path: Path) -> None:
    home = tmp_path / "home"
    m_db = metrics_db_path(home)
    l_db = ledger_db_path(home)
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(tmp_path), project_type=ProjectType.GROWTH),
    )

    # Seed metrics that should trigger observer proposals (high retry, context pressure, rate limit, no librarian calls)
    for i in range(4):
        record_run(
            lane="primary",
            item=f"X{i}",
            agent="claude",
            model="sonnet",
            effort="medium",
            duration_sec=600,
            attempts=2 if i < 2 else 1,
            status="success",
            rate_limited=(i < 2),
            context_peak=600_000 if i == 0 else 250_000,
            context_window=1_000_000,
            compacted=(i == 0),
            db_path=m_db,
        )
    record_tool_call("calculate", query="2+2", hits=1, ms=1.2, db_path=m_db)

    summary = summarize_metrics(days=7, db_path=m_db)
    assert summary["total_runs"] == 4
    assert summary["rate_limited_runs"] == 2
    assert summary["compacted_sessions"] == 1

    report = observe_workflow(cfg, days=14, home=home, persist=True)
    categories = {item["category"] for item in report["observations"]}
    assert "sizing" in categories
    assert "model" in categories
    assert "lanes" in categories
    assert "tools" in categories  # librarian unused on growth repo

    # Deduplication: running observe again should not duplicate proposals
    before_count = len(list_improvements(db_path=l_db))
    observe_workflow(cfg, days=14, home=home, persist=True)
    assert len(list_improvements(db_path=l_db)) == before_count

    # User improvement request lifecycle
    req = add_improvement(
        title="Add Slack notifications when lane hits CHAIN-STOP",
        description="Send a concise message when human input is needed.",
        source="user",
        category="workflow",
        db_path=l_db,
    )
    assert req["status"] == "requested"
    updated = update_improvement_status(req["id"], "accepted", notes="Good idea", db_path=l_db)
    assert updated["status"] == "accepted"


def test_builtin_librarian_and_mcp_tools(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "billing.py").write_text(
        "def compute_invoice_total(items):\n    return sum(items)\n", encoding="utf-8"
    )
    (repo / "README.md").write_text("# Billing Guide\nInvoices are computed in `billing.py`.\n", encoding="utf-8")

    home = tmp_path / "home"
    lib = BuiltinLibrarian(repo, home / "librarian" / "demo.sqlite")
    stats = lib.refresh()
    assert stats["indexed"] == 2
    assert any(h["path"] == "billing.py" for h in lib.search_files("compute_invoice_total"))
    assert any(s["name"] == "compute_invoice_total" for s in lib.find_symbol("compute_invoice"))

    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.BROWNFIELD),
    )
    # Attach a mock 212-page web-guidance shelf folder and verify isolated on-demand querying
    shelf_dir = tmp_path / "modern-web-guidance"
    shelf_dir.mkdir()
    (shelf_dir / "dialogs.md").write_text(
        "# Native Dialogs & Popovers\nUse `<dialog>` with `closedby='any'` for light dismiss.\n",
        encoding="utf-8",
    )
    cfg.tools.shelves["web-guidance"].folder = str(shelf_dir)
    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _exercise_mcp() -> None:
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert {"clock_now", "clock_diff", "calculate", "search_code", "improvement_request", "workflow_observe"} <= names

        calc_res = await mcp.call_tool("calculate", {"expression": "pct(25, 200)"})
        assert "12.5" in str(calc_res)

        clock_res = await mcp.call_tool("clock_now", {"timezone": "UTC"})
        assert "UTC" in str(clock_res)

        imp_res = await mcp.call_tool(
            "improvement_request",
            {"title": "Support custom commit templates", "description": "Allow team PR conventions."},
        )
        assert "Support custom commit templates" in str(imp_res)

        # Refresh and query the isolated web-guidance shelf without polluting project searches
        ref_res = await mcp.call_tool("refresh_index", {"shelf": "web-guidance"})
        assert '"indexed": 1' in str(ref_res)
        shelf_hits = await mcp.call_tool("search_docs", {"query": "dialog light dismiss", "shelf": "web-guidance"})
        assert "dialogs.md" in str(shelf_hits)
        proj_hits = await mcp.call_tool("search_docs", {"query": "dialog light dismiss"})
        assert "dialogs.md" not in str(proj_hits)

    asyncio.run(_exercise_mcp())
