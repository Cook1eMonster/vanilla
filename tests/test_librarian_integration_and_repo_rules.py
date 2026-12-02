"""Tests for 1-project-per-repo enforcement, Librarian MCP parity, lane model routing, and PreToolUse nudge hook."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from vanilla.config import AgentName, LaneConfig, ProjectConfig, ProjectType, VanillaConfig
from vanilla.lanes import QueueItem, resolve_lane_model
from vanilla.mcp_server import build_mcp_server
from vanilla.templates import apply_generated_files
from vanilla.tools.librarian import BuiltinLibrarian


def test_one_project_per_repository_enforced_and_path_lookup(tmp_path: Path) -> None:
    repo_a = tmp_path / "alpha"
    repo_b = tmp_path / "beta"
    lane_a = tmp_path / "alpha-lane2"
    (repo_a / "src").mkdir(parents=True)
    repo_b.mkdir()
    lane_a.mkdir()

    cfg = VanillaConfig(onboarded=True)
    cfg.register_project(
        ProjectConfig(name="alpha", path=str(repo_a), remote="https://github.com/Owner/Alpha.git"),
        lanes=[LaneConfig(name="primary", folder=str(repo_a)), LaneConfig(name="secondary", folder=str(lane_a))],
    )

    # Duplicate path under a different name is rejected
    with pytest.raises(ValueError, match="one project per repository"):
        cfg.register_project(ProjectConfig(name="alpha-copy", path=str(repo_a)))

    # Duplicate Git remote (SSH vs HTTPS) under a different name at another path is rejected
    with pytest.raises(ValueError, match="one project per repository"):
        cfg.register_project(ProjectConfig(name="alpha-clone", path=str(repo_b), remote="git@github.com:owner/alpha.git"))

    # Updating the SAME project by name is allowed
    cfg.register_project(ProjectConfig(name="alpha", path=str(repo_a), remote="https://github.com/Owner/Alpha.git"))

    # Distinct repo succeeds
    cfg.register_project(ProjectConfig(name="beta", path=str(repo_b), remote="https://github.com/Owner/Beta.git"))
    assert {p.name for p in cfg.list_projects()} == {"alpha", "beta"}

    # Path lookup resolves root, subdir, and lane folder back to the single owning project
    assert cfg.find_project_for_path(repo_a).name == "alpha"
    assert cfg.find_project_for_path(repo_a / "src").name == "alpha"
    assert cfg.find_project_for_path(lane_a).name == "alpha"
    assert cfg.find_project_for_path(repo_b).name == "beta"
    assert cfg.find_project_for_path(tmp_path / "unrelated") is None


def test_librarian_search_specs_and_find_callers_builtin_and_mcp(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    (repo / "openspec" / "specs").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "openspec" / "specs" / "billing.md").write_text(
        "# Billing Spec\nInvoices must never be billed twice when retries happen.\n",
        encoding="utf-8",
    )
    (repo / "src" / "calc.py").write_text(
        "def compute_invoice_total(cents: int) -> int:\n    return cents\n",
        encoding="utf-8",
    )
    (repo / "src" / "service.py").write_text(
        "from calc import compute_invoice_total\n\n"
        "def charge(cents: int) -> int:\n    return compute_invoice_total(cents)\n",
        encoding="utf-8",
    )

    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="app", path=str(repo), project_type=ProjectType.GROWTH),
    )
    db = cfg.librarian_db_path("app", home=home)
    assert db is not None
    lib = BuiltinLibrarian(repo, db)
    lib.refresh()

    specs = lib.search_specs("invoices billed twice")
    assert specs and specs[0]["path"] == "openspec/specs/billing.md"

    callers = lib.find_callers("compute_invoice_total")
    assert len(callers) == 1
    assert callers[0]["path"] == "src/service.py"
    assert callers[0]["line_no"] == 4

    mcp = build_mcp_server(cfg=cfg, home=home, profile="full")

    async def _check() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert {"search_specs", "find_callers"} <= names
        spec_out = str(await mcp.call_tool("search_specs", {"query": "invoices billed twice"}))
        assert "billing.md" in spec_out
        caller_out = str(await mcp.call_tool("find_callers", {"name": "compute_invoice_total"}))
        assert "src/service.py" in caller_out

    asyncio.run(_check())


def test_resolve_lane_model_routes_routine_items_to_sonnet() -> None:
    cfg = VanillaConfig(onboarded=True)
    lane = LaneConfig(name="primary", folder=".")

    # Routine check & docs items route to Sonnet on Claude / Flash on Gemini
    check_item = QueueItem(item_id="C1", kind="check", model="", effort="", description="Verify CI green")
    docs_item = QueueItem(item_id="D1", kind="build", model="", effort="", description="docs: update README")
    hard_item = QueueItem(item_id="B1", kind="build", model="", effort="", description="Refactor auth flow")
    explicit_opus = QueueItem(item_id="B2", kind="check", model="opus", effort="high", description="Audit security")

    assert resolve_lane_model(cfg, lane, check_item, AgentName.CLAUDE) == "sonnet"
    assert resolve_lane_model(cfg, lane, docs_item, AgentName.CLAUDE) == "sonnet"
    assert resolve_lane_model(cfg, lane, check_item, AgentName.GEMINI) == "gemini-2.5-flash"
    assert resolve_lane_model(cfg, lane, hard_item, AgentName.CLAUDE) == ""
    assert resolve_lane_model(cfg, lane, explicit_opus, AgentName.CLAUDE) == "opus"
    assert resolve_lane_model(cfg, lane, explicit_opus, AgentName.CLAUDE, failed_over=True) == ""


def test_generated_pretooluse_librarian_nudge_hook(tmp_path: Path) -> None:
    repo = tmp_path / "my-repo"
    repo.mkdir()
    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="my-repo", path=str(repo)),
    )
    apply_generated_files(cfg, home=home)

    hook = home / "hooks" / "nudge-librarian.py"
    assert hook.is_file()
    hooks_json = json.loads((home / "generated" / "claude-clock-hook.json").read_text(encoding="utf-8"))
    assert "PreToolUse" in hooks_json["hooks"]

    def run_hook(payload: dict) -> str:
        proc = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0
        return proc.stdout.strip()

    sid = f"test-{uuid.uuid4().hex[:12]}"
    # Broad Bash rg inside registered repo triggers nudge naming exact project
    out1 = run_hook({"cwd": str(repo), "session_id": sid, "tool_name": "Bash", "tool_input": {"command": "rg foo src/"}})
    assert "my-repo" in out1 and "mcp__vanilla__*" in out1

    # Non-search command does not fire
    assert run_hook({"cwd": str(repo), "session_id": sid, "tool_name": "Bash", "tool_input": {"command": "pytest -q"}}) == ""

    # Unregistered folder does not fire
    assert run_hook({"cwd": str(tmp_path / "other"), "session_id": sid, "tool_name": "Grep", "tool_input": {"pattern": "foo"}}) == ""

    # Second broad search fires (nudge 2 of 2); third is suppressed by cap
    out2 = run_hook({"cwd": str(repo), "session_id": sid, "tool_name": "Glob", "tool_input": {"pattern": "**/*.py"}})
    assert "my-repo" in out2
    out3 = run_hook({"cwd": str(repo), "session_id": sid, "tool_name": "Grep", "tool_input": {"pattern": "bar"}})
    assert out3 == ""
