"""Light workflow metrics store + Claude/Gemini session log ingestion.

Stores numbers, durations, tool names, and counts — never source code or personal data.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from vanilla.config import vanilla_home

SEARCH_TOOLS = ("search_code", "search_docs", "search_history")
FOLLOW_UP_SECONDS = 120


def metrics_db_path(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "metrics.sqlite"


def connect_metrics(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or metrics_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            lane TEXT NOT NULL,
            item TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'build',
            agent TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            effort TEXT NOT NULL DEFAULT '',
            duration_sec REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            rate_limited INTEGER NOT NULL DEFAULT 0,
            stop_reason TEXT NOT NULL DEFAULT '',
            context_peak INTEGER NOT NULL DEFAULT 0,
            context_window INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            compacted INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_runs_ts ON runs(ts);

        CREATE TABLE IF NOT EXISTS tool_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            tool TEXT NOT NULL,
            query TEXT NOT NULL DEFAULT '',
            hits INTEGER NOT NULL DEFAULT 0,
            ms REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_tool_calls_ts ON tool_calls(ts);
        """
    )
    return con


def record_run(
    *,
    lane: str,
    item: str,
    agent: str,
    status: str,
    kind: str = "build",
    model: str = "",
    effort: str = "",
    duration_sec: float = 0.0,
    attempts: int = 1,
    rate_limited: bool = False,
    stop_reason: str = "",
    context_peak: int = 0,
    context_window: int = 0,
    output_tokens: int = 0,
    compacted: bool = False,
    db_path: Path | None = None,
    ts: str | None = None,
) -> int:
    con = connect_metrics(db_path)
    try:
        cur = con.execute(
            """
            INSERT INTO runs(
                ts, lane, item, kind, agent, model, effort, duration_sec,
                attempts, status, rate_limited, stop_reason,
                context_peak, context_window, output_tokens, compacted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts or datetime.now(UTC).isoformat(timespec="seconds"),
                lane,
                item,
                kind,
                agent,
                model,
                effort,
                round(duration_sec, 2),
                attempts,
                status,
                int(rate_limited),
                stop_reason[:500],
                context_peak,
                context_window,
                output_tokens,
                int(compacted),
            ),
        )
        con.commit()
        return int(cur.lastrowid or 0)
    finally:
        con.close()


def record_tool_call(
    tool: str,
    *,
    query: str = "",
    hits: int = 0,
    ms: float = 0.0,
    db_path: Path | None = None,
    ts: str | None = None,
) -> None:
    con = connect_metrics(db_path)
    try:
        con.execute(
            "INSERT INTO tool_calls(ts, tool, query, hits, ms) VALUES (?, ?, ?, ?, ?)",
            (
                ts or datetime.now(UTC).isoformat(timespec="seconds"),
                tool,
                query[:200],
                hits,
                round(ms, 2),
            ),
        )
        con.commit()
    finally:
        con.close()


def _words(query: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", query.lower()) if len(w) >= 5}


def _median(vals: list[float]) -> float:
    return round(statistics.median(vals), 2) if vals else 0.0


def summarize_metrics(
    *,
    days: int = 7,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since_iso = (now - timedelta(days=days)).isoformat(timespec="seconds")
    con = connect_metrics(db_path)
    try:
        run_rows = con.execute("SELECT * FROM runs WHERE ts >= ? ORDER BY ts", (since_iso,)).fetchall()
        call_rows = con.execute("SELECT * FROM tool_calls WHERE ts >= ? ORDER BY ts", (since_iso,)).fetchall()
    finally:
        con.close()

    by_lane: dict[str, list[sqlite3.Row]] = defaultdict(list)
    by_model: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    context_ratios: list[float] = []
    compacted_count = 0
    rate_limit_count = 0

    for r in run_rows:
        by_lane[r["lane"]].append(r)
        by_model[(r["agent"], r["model"] or "default", r["effort"] or "default")].append(r)
        if r["context_peak"] > 0 and r["context_window"] > 0:
            context_ratios.append(r["context_peak"] / r["context_window"])
        compacted_count += int(r["compacted"])
        rate_limit_count += int(r["rate_limited"])

    lane_summary = {}
    for lane, rows in sorted(by_lane.items()):
        durations = [float(r["duration_sec"]) for r in rows]
        retries = sum(1 for r in rows if int(r["attempts"]) > 1)
        succeeded = sum(1 for r in rows if r["status"] == "success")
        stopped = sum(1 for r in rows if r["status"] == "stopped")
        failed = sum(1 for r in rows if r["status"] not in ("success", "stopped"))
        lane_summary[lane] = {
            "runs": len(rows),
            "succeeded": succeeded,
            "stopped": stopped,
            "failed": failed,
            "retries": retries,
            "median_minutes": round(_median(durations) / 60.0, 2),
        }

    model_summary = []
    for (agent, model, effort), rows in sorted(by_model.items()):
        durations = [float(r["duration_sec"]) for r in rows]
        retries = sum(1 for r in rows if int(r["attempts"]) > 1)
        peaks = [
            r["context_peak"] / r["context_window"]
            for r in rows
            if r["context_peak"] > 0 and r["context_window"] > 0
        ]
        model_summary.append(
            {
                "agent": agent,
                "model": model,
                "effort": effort,
                "runs": len(rows),
                "retries": retries,
                "retry_rate": round(retries / len(rows), 3) if rows else 0.0,
                "median_minutes": round(_median(durations) / 60.0, 2),
                "median_context_pct": round(_median(peaks) * 100.0, 1) if peaks else 0.0,
            }
        )

    by_tool: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for c in call_rows:
        by_tool[c["tool"]].append(c)

    tool_summary = {}
    for tool, recs in sorted(by_tool.items()):
        lat = [float(r["ms"]) for r in recs]
        tool_summary[tool] = {
            "calls": len(recs),
            "median_ms": _median(lat),
            "empty_hits": sum(1 for r in recs if r["tool"] in SEARCH_TOOLS and int(r["hits"]) == 0),
        }

    # Detect repeated searches on the same subject within FOLLOW_UP_SECONDS
    searches = [c for c in call_rows if c["tool"] in SEARCH_TOOLS]
    repeated_searches: list[tuple[str, str]] = []
    for a, b in zip(searches, searches[1:], strict=False):
        try:
            ta = datetime.fromisoformat(a["ts"])
            tb = datetime.fromisoformat(b["ts"])
        except ValueError:
            continue
        gap = (tb - ta).total_seconds()
        if (
            a["tool"] == b["tool"]
            and 0 <= gap <= FOLLOW_UP_SECONDS
            and a["query"] != b["query"]
            and (_words(a["query"]) & _words(b["query"]))
        ):
            repeated_searches.append((a["query"], b["query"]))

    return {
        "window_days": days,
        "total_runs": len(run_rows),
        "total_tool_calls": len(call_rows),
        "rate_limited_runs": rate_limit_count,
        "compacted_sessions": compacted_count,
        "median_context_pct": round(_median(context_ratios) * 100.0, 1) if context_ratios else 0.0,
        "max_context_pct": round(max(context_ratios) * 100.0, 1) if context_ratios else 0.0,
        "lanes": lane_summary,
        "models": model_summary,
        "tools": tool_summary,
        "repeated_searches": len(repeated_searches),
        "repeated_search_samples": repeated_searches[:5],
    }


def read_claude_session_stats(path: Path) -> dict[str, Any]:
    """Read deduplicated token & compaction metrics from a Claude Code `.jsonl` session file."""
    per_request: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    title = ""
    compacted = False
    first_ts: str | None = None
    last_ts: str | None = None

    with path.open(encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            if '"usage"' not in line and "compact" not in line and "custom-title" not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "custom-title":
                title = rec.get("customTitle") or rec.get("title") or title
            if rec.get("isCompactSummary") or rec.get("subtype") == "compact_boundary":
                compacted = True
            msg = rec.get("message")
            if not isinstance(msg, dict) or rec.get("isSidechain"):
                continue
            usage = msg.get("usage")
            if not usage:
                continue
            key = msg.get("id") or rec.get("requestId") or f"line-{idx}"
            if key not in per_request:
                order.append(key)
                per_request[key] = {"written": 0, "usage": usage}
            out_toks = int(usage.get("output_tokens") or 0)
            if out_toks >= per_request[key]["written"]:
                per_request[key]["written"] = out_toks
                per_request[key]["usage"] = usage
            ts = rec.get("timestamp")
            if ts:
                first_ts = first_ts or ts
                last_ts = ts

    peak = 0
    written = 0
    for key in order:
        u = per_request[key]["usage"]
        written += per_request[key]["written"]
        held = (
            int(u.get("input_tokens") or 0)
            + int(u.get("cache_read_input_tokens") or 0)
            + int(u.get("cache_creation_input_tokens") or 0)
        )
        peak = max(peak, held)

    return {
        "title": title or path.stem[:12],
        "requests": len(order),
        "output_tokens": written,
        "context_peak": peak,
        "compacted": compacted,
        "first_ts": first_ts,
        "last_ts": last_ts,
    }


def scan_claude_project_sessions(
    project_folder: Path | str,
    *,
    sessions_base: str = "~/.claude/projects",
    days: int = 7,
) -> list[dict[str, Any]]:
    """Scan recent Claude Code session logs for a specific project folder."""
    base = Path(os.path.expanduser(sessions_base))
    folder_slug = re.sub(r"[:\\/]", "-", str(Path(project_folder)))
    target = base / folder_slug
    if not target.is_dir():
        return []
    cutoff = datetime.now(UTC).timestamp() - days * 86400
    results = []
    for p in sorted(target.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.stat().st_mtime < cutoff:
            continue
        stats = read_claude_session_stats(p)
        if stats["requests"] > 0:
            results.append(stats)
    return results
