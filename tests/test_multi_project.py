"""Fast offline tests for Multi-Project Workspaces & strict per-repo Librarian/Studio/Inbox isolation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import (
    LaneConfig,
    ProjectConfig,
    ProjectType,
    VanillaConfig,
    load_config,
    save_config,
)
from vanilla.design_canvas import MockupSpec, render_kanban_board_html, write_mockup_artifact
from vanilla.mcp_server import build_mcp_server
from vanilla.studio import create_openspec_handoff, list_coordinator_inbox


def test_multi_project_strict_librarian_lanes_studio_and_inbox_isolation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_WSL_TASKLIST", "1")
    home = tmp_path / "vhome"
    repo_a = tmp_path / "clinic-app"
    repo_b = tmp_path / "kids-game"
    repo_a.mkdir()
    repo_b.mkdir()

    # Put completely distinct code symbols in each repo
    (repo_a / "triage.py").write_text(
        "def compute_anesthesia_dose(weight_kg: float) -> float:\n    return weight_kg * 2.0\n",
        encoding="utf-8",
    )
    (repo_b / "dragon.py").write_text(
        "def spawn_fire_dragon(level: int) -> str:\n    return f'dragon-{level}'\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()

    # 1. Register Project A and Project B via CLI (`vanilla projects add`)
    ra = runner.invoke(app, ["projects", "add", str(repo_a), "--name", "clinic-app"])
    assert ra.exit_code == 0, ra.output
    assert "clinic-app" in ra.output

    # Add a custom lane ONLY on Project A
    r_lane = runner.invoke(app, ["lanes", "add", "cardiology", "--folder", str(repo_a)])
    assert r_lane.exit_code == 0, r_lane.output

    # Drop an OpenSpec ticket + mockup ONLY on Project A
    cfg_a = load_config(home)
    create_openspec_handoff(
        cfg_a,
        slug="dose-calc",
        title="Anesthesia Dose Calculator",
        summary="Safe weight-based dose calculation.",
        tasks=["Add unit tests"],
        home=home,
    )
    m_a = write_mockup_artifact(
        MockupSpec(slug="triage-ui", title="Triage UI", goal="Fast ward check"),
        home=home,
        project_slug=cfg_a.project_slug(),
    )
    assert "projects/clinic-app/studio/mockups/triage-ui" in m_a["html"].replace("\\", "/")

    # Now add Project B (activates Project B)
    rb = runner.invoke(app, ["projects", "add", str(repo_b), "--name", "kids-game"])
    assert rb.exit_code == 0, rb.output

    # Verify BOTH isolated Librarian SQLite databases exist separately!
    db_a = home / "librarian" / "clinic-app.sqlite"
    db_b = home / "librarian" / "kids-game.sqlite"
    assert db_a.exists()
    assert db_b.exists()

    # Verify Project B has its OWN lanes (no 'cardiology' lane!) and its OWN empty Coordinator inbox!
    cfg_b = load_config(home)
    assert cfg_b.active_project == "kids-game"
    assert [ln.name for ln in cfg_b.lanes] == ["primary"]
    assert list_coordinator_inbox(cfg=cfg_b, home=home) == []

    # Kanban board for Project B lives in projects/kids-game/studio/kanban.html and has 0 tickets from Project A
    kb_b = render_kanban_board_html(cfg_b, home=home)
    assert "projects/kids-game/studio/kanban.html" in str(kb_b).replace("\\", "/")
    assert "Anesthesia Dose Calculator" not in kb_b.read_text(encoding="utf-8")

    # 2. Verify Librarian NEVER mingles books across repos (via MCP tools!)
    mcp = build_mcp_server(cfg=cfg_b, home=home, profile="full")

    async def _check_mcp():
        # Active project is kids-game -> finds spawn_fire_dragon, does NOT find compute_anesthesia_dose
        _, hit_b = await mcp.call_tool("search_code", {"query": "spawn_fire_dragon"})
        assert "dragon.py" in hit_b["result"]
        _, miss_a = await mcp.call_tool("search_code", {"query": "compute_anesthesia_dose"})
        assert "No matching code found" in miss_a["result"]

        # Explicitly querying project='clinic-app' finds ONLY clinic-app's isolated library!
        _, hit_a = await mcp.call_tool(
            "search_code", {"query": "compute_anesthesia_dose", "project": "clinic-app"}
        )
        assert "triage.py" in hit_a["result"]
        _, miss_b = await mcp.call_tool(
            "search_code", {"query": "spawn_fire_dragon", "project": "clinic-app"}
        )
        assert "No matching code found" in miss_b["result"]

        # projects_list reports both projects with separate DB paths
        _, plist = await mcp.call_tool("projects_list", {})
        pdata = json.loads(plist["result"])
        assert pdata["active_project"] == "kids-game"
        assert {p["name"] for p in pdata["projects"]} == {"clinic-app", "kids-game"}

        # projects_switch switches active project cleanly
        _, psw = await mcp.call_tool("projects_switch", {"name": "clinic-app"})
        sdata = json.loads(psw["result"])
        assert sdata["active_project"] == "clinic-app"
        assert "cardiology" in sdata["lanes"]

    asyncio.run(_check_mcp())

    # 3. Switch back & verify Project A's custom lane + inbox ticket are 100% preserved!
    r_use = runner.invoke(app, ["projects", "use", "clinic-app"])
    assert r_use.exit_code == 0, r_use.output
    cfg_back = load_config(home)
    assert cfg_back.active_project == "clinic-app"
    assert "cardiology" in [ln.name for ln in cfg_back.lanes]
    assert len(list_coordinator_inbox(cfg=cfg_back, home=home)) == 1

    # 4. List, info, and remove (code folder untouched!)
    r_list = runner.invoke(app, ["projects", "list"])
    assert r_list.exit_code == 0 and "clinic-app" in r_list.output and "kids-game" in r_list.output

    r_info = runner.invoke(app, ["projects", "info", "kids-game"])
    assert r_info.exit_code == 0 and "kids-game.sqlite" in r_info.output

    r_rm = runner.invoke(app, ["projects", "remove", "kids-game", "--delete-index"])
    assert r_rm.exit_code == 0
    assert repo_b.is_dir()  # NEVER deletes user code!
    assert not db_b.exists()  # Deleted index because --delete-index was passed


def test_legacy_single_project_config_auto_migrates_into_projects_registry(tmp_path: Path):
    home = tmp_path / "legacy-home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="legacy-repo", path=str(tmp_path), project_type=ProjectType.MATURE),
        lanes=[LaneConfig(name="primary", folder=str(tmp_path))],
    )
    save_config(cfg, home=home)
    loaded = load_config(home)
    assert loaded.active_project == "legacy-repo"
    assert "legacy-repo" in loaded.projects
    assert [ln.name for ln in loaded.projects["legacy-repo"].lanes] == ["primary"]


def test_managed_gpu_librarian_repos_yaml_isolates_every_project(tmp_path: Path):
    import yaml

    from vanilla.managed_librarian import render_repos_yaml

    p1 = tmp_path / "alpha"
    p2 = tmp_path / "beta"
    p1.mkdir()
    p2.mkdir()
    cfg = VanillaConfig()
    cfg.register_project(ProjectConfig(name="alpha", path=str(p1)), activate=True)
    cfg.register_project(ProjectConfig(name="beta", path=str(p2)), activate=False)

    doc = yaml.safe_load(render_repos_yaml(cfg, home=tmp_path / "home"))
    assert "alpha" in doc["repos"]
    assert "beta" in doc["repos"]
    assert doc["repos"]["alpha"]["folder"] != doc["repos"]["beta"]["folder"]
