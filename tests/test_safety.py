"""Fast offline tests for Do-No-Harm instructions, Secret/PII leak guard, weekly scan & Git hooks."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from vanilla.cli import app
from vanilla.config import AgentName, LaneConfig, ProjectConfig, VanillaConfig, save_config
from vanilla.factory_runner import run_factory_go
from vanilla.mcp_server import build_mcp_server
from vanilla.routines import run_weekly_research, scan_project_vulnerabilities
from vanilla.safety import DO_NO_HARM_RULES, install_git_safety_hooks, scan_for_secrets_and_pii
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
    (repo / "fixture.py").write_text(
        'USER_EMAIL = "alice@example.com"\n'
        'DB_PASSWORD = "changeme_placeholder"\n'
        'PATIENT_NAME = "Jane Doe"\n',
        encoding="utf-8",
    )
    clean = scan_for_secrets_and_pii(repo, strict=True)
    assert clean["ok"] is True
    assert clean["errors"] == 0
    assert clean["warnings"] == 0

    # Expose synthetic fake API key, hardcoded password, SSN, email, phone, medical PII & .env
    fake_key = "sk-ant-" + ("A" * 24)
    (repo / "bad.py").write_text(
        f'API_KEY = "{fake_key}"\n'
        'DB_PASSWORD = "Sup3rRealProdPassword99!"\n'
        'SSN = "123-45-6789"\n'
        'CONTACT = "doctor@hospital-real.org"\n'
        'PHONE = "+33 6 12 34 56 78"\n'
        'PATIENT_NAME = "Henri Dupont"\n',
        encoding="utf-8",
    )
    (repo / ".env").write_text("SECRET=123\n", encoding="utf-8")

    dirty = scan_for_secrets_and_pii(repo, strict=False)
    assert dirty["ok"] is False
    rules = {f["rule"] for f in dirty["findings"]}
    assert {
        "anthropic-api-key",
        "hardcoded-password",
        "possible-ssn",
        "tracked-env-file",
        "possible-personal-email",
        "possible-phone-number",
        "possible-medical-pii",
    }.issubset(rules)

    # Under --strict, even a file with ONLY medical PII or phone blocks `ok`
    med_only = tmp_path / "med"
    med_only.mkdir()
    (med_only / "record.py").write_text('patient_name = "Marie Martin"\n', encoding="utf-8")
    assert scan_for_secrets_and_pii(med_only, strict=False)["ok"] is True
    assert scan_for_secrets_and_pii(med_only, strict=True)["ok"] is False


def test_weekly_dependabot_scan_includes_secret_and_pii_guard(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.setenv("VANILLA_SKIP_AUDIT", "1")
    home = tmp_path / "vhome"
    repo = tmp_path / "clinic-app"
    repo.mkdir()
    (repo / "config.py").write_text('db_password = "RealClinicPassword42!"\n', encoding="utf-8")

    cfg = VanillaConfig(project=ProjectConfig(name="clinic-app", path=str(repo), stack=["python"]))
    save_config(cfg, home=home)

    findings = scan_project_vulnerabilities(cfg)
    joined = "\n".join(findings)
    assert "Secret & PII Leak Guard" in joined
    assert "hardcoded-password" in joined

    brief = run_weekly_research(cfg, skip_network=True, home=home)
    brief_text = brief.read_text(encoding="utf-8")
    assert "Secret & PII Leak Guard" in brief_text
    assert "hardcoded-password" in brief_text


def test_git_pre_commit_hook_blocks_secret_and_medical_pii(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    repo = tmp_path / "hooked-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test Dev"], cwd=repo, check=True)

    hooks = install_git_safety_hooks(repo, strict=True)
    assert len(hooks) == 2
    assert (repo / ".git" / "hooks" / "pre-commit").exists()
    assert (repo / ".git" / "hooks" / "pre-push").exists()

    # Attempt commit with exposed patient record -> hook MUST block (exit != 0)
    (repo / "patient.py").write_text('patient_name = "Claire Moreau"\n', encoding="utf-8")
    subprocess.run(["git", "add", "patient.py"], cwd=repo, check=True)
    blocked = subprocess.run(
        ["git", "commit", "-m", "should be blocked"],
        cwd=repo,
        capture_output=True,
        text=True,
        env={**dict(**__import__("os").environ), "VANILLA_HOME": str(home)},
    )
    assert blocked.returncode != 0

    # Replace with synthetic placeholder -> commit succeeds
    (repo / "patient.py").write_text('patient_name = "Jane Doe"\n', encoding="utf-8")
    subprocess.run(["git", "add", "patient.py"], cwd=repo, check=True)
    allowed = subprocess.run(
        ["git", "commit", "-m", "synthetic fixture ok"],
        cwd=repo,
        capture_output=True,
        text=True,
        env={**dict(**__import__("os").environ), "VANILLA_HOME": str(home)},
    )
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr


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
        _, out = await mcp.call_tool("safety_check", {"path": str(repo), "strict": True})
        data = json.loads(out["result"])
        assert data["ok"] is True
        assert data["errors"] == 0

    asyncio.run(_run())
