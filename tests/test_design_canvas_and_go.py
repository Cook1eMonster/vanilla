"""Fast offline tests for Vanilla Studio Design Canvas, 01/02/03 animations, Kanban board & `vanilla go`."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import LaneConfig, ProjectConfig, VanillaConfig, save_config
from vanilla.design_canvas import (
    MAX_INSPIRATION_SITES,
    MockupSpec,
    detect_animation_sequence,
    read_mockup_feedback,
    recommend_design_sites,
    render_kanban_board_html,
    start_canvas_server,
    write_mockup_artifact,
)
from vanilla.factory_runner import AUTOPILOT_POSTURE, run_factory_go, save_project_blueprint
from vanilla.mcp_server import build_mcp_server
from vanilla.studio import create_openspec_handoff

# Minimal valid 1x1 transparent PNG bytes
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_design_inspiration_capped_at_three_with_dribbble():
    for topic in ("", "dashboard", "mobile app", "scroll animation", "hospital schedule"):
        sites = recommend_design_sites(topic)
        assert 1 <= len(sites) <= MAX_INSPIRATION_SITES == 3
        assert any("dribbble" in s["name"].lower() for s in sites)


def test_animation_sequence_sorts_naturally_01_02_10(tmp_path: Path):
    frames_dir = tmp_path / "anim"
    frames_dir.mkdir()
    # Create out-of-order filenames to verify natural numeric sort (01, 02, 10 — NOT 01, 10, 02)
    for name in ("10.png", "02.png", "01.png", "notes.txt"):
        p = frames_dir / name
        p.write_bytes(TINY_PNG if name.endswith(".png") else b"ignore me")

    seq = detect_animation_sequence(
        frames_dir,
        motion_description="Smooth spring fade between frames",
        fps=8,
        effect="spring",
    )
    basenames = [Path(f).name for f in seq.frames]
    assert basenames == ["01.png", "02.png", "10.png"]
    assert seq.fps == 8
    assert seq.effect == "spring"


def test_mockup_canvas_http_roundtrip_and_feedback(tmp_path: Path):
    home = tmp_path / "vanilla-home"
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    (frames_dir / "01.png").write_bytes(TINY_PNG)
    (frames_dir / "02.png").write_bytes(TINY_PNG)

    seq = detect_animation_sequence(frames_dir, motion_description="Gentle slide", fps=6)
    spec = MockupSpec(
        slug="schedule-home",
        title="Schedule Home",
        goal="See weekly coverage at a glance",
        animation=seq,
    )
    paths = write_mockup_artifact(spec, home=home)
    html_text = Path(paths["html"]).read_text(encoding="utf-8")
    assert "Vanilla Studio" in html_text
    assert "Dribbble" in html_text
    assert "Animation Preview" in html_text
    assert "Save Feedback for Agent" in html_text

    # Before saving, feedback reader reports waiting patiently
    before = read_mockup_feedback("schedule-home", home=home)
    assert before["has_feedback"] is False

    # Spin up local canvas server on an ephemeral port and exercise GET + POST /api/save
    server, url, _thread = start_canvas_server(Path(paths["dir"]), port=0)
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "Schedule Home" in body

        payload = json.dumps(
            {
                "slug": "schedule-home",
                "blocks": [{"id": "b-nav", "label": "Top Bar", "x": 10, "y": 10, "w": 800, "h": 50}],
                "pins": [{"x": 120, "y": 90, "comment": "Make shift status pill larger"}],
                "notes": "Keep colors calm and modern.",
                "sketch_png": "data:image/png;base64,AAAA",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{url}api/save",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True

        with urllib.request.urlopen(f"{url}api/feedback", timeout=5) as resp:
            assert resp.status == 200
            saved = json.loads(resp.read().decode("utf-8"))
            assert saved["notes"] == "Keep colors calm and modern."
    finally:
        server.shutdown()
        server.server_close()

    after = read_mockup_feedback("schedule-home", home=home)
    assert after["has_feedback"] is True
    assert after["has_sketch"] is True
    assert "sketch_png" not in after  # stripped from concise agent payload
    assert after["pins"][0]["comment"] == "Make shift status pill larger"


def test_blueprint_kanban_and_vanilla_go_modes(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    repo = tmp_path / "demo-app"
    repo.mkdir()
    queue_file = repo / "build-queue.md"
    queue_file.write_text(
        "- [x] 0.1 Bootstrap repo\n"
        "- [ ] 1.1 | build | default | Create home screen from approved mockup\n",
        encoding="utf-8",
    )

    cfg = VanillaConfig(
        project=ProjectConfig(name="demo-app", path=str(repo)),
        lanes=[LaneConfig(name="primary", folder=str(repo), queue_file="build-queue.md")],
    )
    save_config(cfg, home=home)

    # 1. Blueprint reconciliation
    bp = save_project_blueprint(
        project_name="demo-app",
        goal="Build a calm personal habit tracker",
        desired_features=["Daily check-in", "Streaks", "AR hologram coach"],
        mvp_features=["Daily check-in", "Streaks"],
        mockup_slugs=["home-ui"],
        home=home,
    )
    assert bp["deferred_features"] == ["AR hologram coach"]
    assert Path(bp["markdown_path"]).exists()

    # 2. Studio OpenSpec handoff + Kanban board HTML
    create_openspec_handoff(
        cfg,
        slug="daily-checkin",
        title="Daily Check-in Screen",
        summary="Simple one-tap daily check-in.",
        tasks=["Add check-in button and persistence"],
        home=home,
    )
    board_path = render_kanban_board_html(cfg, home=home)
    board_html = board_path.read_text(encoding="utf-8")
    assert "Daily Check-in Screen" in board_html
    assert "1.1" in board_html
    assert "1 completed queue item(s)" in board_html

    # 3. `run_factory_go` dry-run in supervised AND autopilot mode
    sup_logs: list[str] = []
    sup = run_factory_go(cfg, autopilot=False, dry_run=True, notify=False, home=home, log_fn=sup_logs.append)
    assert sup["mode"] == "supervised"
    assert sup["exit_code"] == 0
    assert sup["pending_inbox_count"] == 1
    assert Path(sup["report_path"]).exists()

    auto_logs: list[str] = []
    auto = run_factory_go(cfg, autopilot=True, dry_run=True, notify=False, home=home, log_fn=auto_logs.append)
    assert auto["mode"] == "autopilot"
    assert auto["exit_code"] == 0
    assert "Swiss-clock" in AUTOPILOT_POSTURE
    assert any("AUTOPILOT MODE" in line for line in auto_logs)

    # 4. CLI smoke checks for `vanilla design`, `vanilla studio`, and `vanilla go`
    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()

    r_insp = runner.invoke(app, ["design", "inspire", "dashboard"])
    assert r_insp.exit_code == 0, r_insp.output
    assert "Dribbble" in r_insp.output

    r_mock = runner.invoke(
        app,
        ["design", "mockup", "home-ui", "Home UI", "--goal", "One-tap daily check-in"],
    )
    assert r_mock.exit_code == 0, r_mock.output
    assert "Interactive mockup created" in r_mock.output

    r_board = runner.invoke(app, ["studio", "board"])
    assert r_board.exit_code == 0, r_board.output
    assert "Kanban board ready" in r_board.output

    r_go = runner.invoke(app, ["go", "--dry-run"])
    assert r_go.exit_code == 0, r_go.output
    assert "Factory report:" in r_go.output

    r_go_auto = runner.invoke(app, ["go", "--autopilot", "--yes-autopilot", "--dry-run"])
    assert r_go_auto.exit_code == 0, r_go_auto.output
    assert "Factory report:" in r_go_auto.output


def test_mcp_design_and_studio_tools(tmp_path: Path):
    home = tmp_path / "mcp-home"
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    save_config(cfg, home=home)
    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        for expected in (
            "design_inspiration",
            "design_create_mockup",
            "design_read_feedback",
            "studio_save_blueprint",
            "studio_kanban_board",
        ):
            assert expected in tools

        _, insp = await mcp.call_tool("design_inspiration", {"topic": "mobile"})
        sites = json.loads(insp["result"])
        assert len(sites) == 3

        _, created = await mcp.call_tool(
            "design_create_mockup",
            {"slug": "mobile-nav", "title": "Mobile Nav", "goal": "Fast thumb navigation"},
        )
        c_data = json.loads(created["result"])
        assert Path(c_data["html"]).exists()
        assert "--serve" in c_data["serve_command"]

        _, fb = await mcp.call_tool("design_read_feedback", {"slug": "mobile-nav"})
        assert json.loads(fb["result"])["has_feedback"] is False

        _, board = await mcp.call_tool("studio_kanban_board", {})
        assert Path(json.loads(board["result"])["board_html"]).exists()

    asyncio.run(_run())
