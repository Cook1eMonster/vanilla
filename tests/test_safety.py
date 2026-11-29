"""Fast offline tests for Do-No-Harm instructions, Secret/PII leak guard & pre-flight `vanilla go` block."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import AgentName, LaneConfig, ProjectConfig, VanillaConfig, save_config
from vanilla.factory_runner import run_factory_go
from vanilla.mcp_server import build_mcp_server
from vanilla.safety import DO_NO_HARM_RULES, scan_for_secrets_and_pii
from vanilla.templates import render_agent_instructions


def test_generated_instructions_include_do_no_harm_boundary():
    cfg = VanillaConfig(project=ProjectConfig(name="demo", path="/tmp/demo"))
    for agent in (AgentName.CLAUDE, AgentName.GEMINI):
        text = render_agent_instructions(cfg, agent)
        assert "Responsible Use & Safety Boundary (Do No Harm)" in text
        for rule in DO_NO_HARM_RULES:
            assert rule in text
        assert "safety_check" in text


def test_secret_and_pii_scanner_catches_leaks_and_allows_synthetic(tmp_path: Path):
    repo = tmp_path / "proj"
    repo.mkdir()
    # Clean synthetic fixture should pass with 0 findings
    (repo / "fixture.py").write_text('USER_EMAIL = "alice@example.com"\n', encoding="utf-8")
    clean = scan_for_secrets_and_pii(repo)
    assert clean["ok"] is True
    assert clean["errors"] == 0
    assert clean["warnings"] == 0

    # Expose a synthetic fake Anthropic-shaped key + tracked .env + non-synthetic email
    fake_key = "sk-ant-" + ("A" * 24)
    (repo / "bad.py").write_text(
        f'API_KEY = "{fake_key}"\nCONTACT = "doctor@hospital-real.org"\n',
        encoding="utf-8",
    )
    (repo / ".env").write_text("SECRET=123\n", encoding="utf-8")

    dirty = scan_for_secrets_and_pii(repo)
    assert dirty["ok"] is False
    rules = {f["rule"] for f in dirty["findings"]}
    assert "anthropic-api-key" in rules
    assert "tracked-env-file" in rules
    assert "possible-personal-email" in rules


def test_vanilla_go_blocks_when_secret_exposed(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    repo = tmp_path / "leaky-app"
    repo.mkdir()
    (repo / "build-queue.md").write_text("- [ ] 1.1 | build | default | Do work\n", encoding="utf-8")
    (repo / "secrets.txt").write_text("TOKEN=ghp_" + ("x" * 30) + "\n", encoding="utf-8")

    cfg = VanillaConfig(
        project=ProjectConfig(name="leaky-app", path=str(repo)),
        lanes=[LaneConfig(name="primary", folder=str(repo), queue_file="build-queue.md")],
    )
    save_config(cfg, home=home)

    logs: list[str] = []
    res = run_factory_go(cfg, dry_run=True, notify=False, home=home, log_fn=logs.append)
    assert res["exit_code"] == 2
    assert res["safety_blocked"] is True
    assert res["lanes_run"] == []
    assert any("SAFETY STOP" in ln for ln in logs)

    # CLI `vanilla safety check` exits 2 on error, 0 after fixing
    monkeypatch.setenv("VANILLA_HOME", str(home))
    runner = CliRunner()
    bad = runner.invoke(app, ["safety", "check", str(repo)])
    assert bad.exit_code == 2
    assert "github-token" in bad.output

    (repo / "secrets.txt").unlink()
    good = runner.invoke(app, ["safety", "check", str(repo)])
    assert good.exit_code == 0
    assert "Safety check clean" in good.output


def test_mcp_safety_check_tool(tmp_path: Path):
    home = tmp_path / "mcp-home"
    repo = tmp_path / "clean-repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    cfg = VanillaConfig(project=ProjectConfig(name="clean-repo", path=str(repo)))
    save_config(cfg, home=home)
    mcp = build_mcp_server(cfg=cfg, home=home)

    async def _run():
        tools = {t.name for t in await mcp.list_tools()}
        assert "safety_check" in tools
        _, out = await mcp.call_tool("safety_check", {"path": str(repo)})
        data = json.loads(out["result"])
        assert data["ok"] is True
        assert data["errors"] == 0

    asyncio.run(_run())
