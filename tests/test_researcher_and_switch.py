"""Offline unit tests for the Researcher, Claude<->Gemini switching, and allowance failover."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

from typer.testing import CliRunner

from vanilla.agents.base import AgentRunResult
from vanilla.cli import app
from vanilla.config import AgentName, LaneConfig, ProjectConfig, ProjectType, VanillaConfig
from vanilla.lanes import run_lane
from vanilla.mcp_server import build_mcp_server
from vanilla.researcher import (
    ResearchDomain,
    SearchHit,
    build_research_strategy,
    classify_domain,
    run_research,
)

runner = CliRunner()


class FakeProvider:
    def __init__(self, name: str, responses: list[list[SearchHit]]):
        self.name = name
        self._responses = list(responses)
        self.calls: list[str] = []

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        self.calls.append(query)
        if not self._responses:
            return []
        return self._responses.pop(0)[:limit]


def test_domain_classification_and_strategy_portals() -> None:
    assert classify_domain("FastAPI websocket memory leak python") == ResearchDomain.SOFTWARE
    assert classify_domain("postoperative nausea prophylaxis clinical trial anesthesia") == ResearchDomain.MEDICAL
    assert classify_domain("quantum error correction arxiv preprint") == ResearchDomain.SCIENCE
    assert classify_domain("GDPR directive hospital data compliance") == ResearchDomain.LEGAL

    sw = build_research_strategy("pytest asyncio event loop error")
    assert sw.domain == ResearchDomain.SOFTWARE
    assert sw.queries[0]["provider"] == "google"
    assert any(q["provider"] == "stackoverflow" for q in sw.queries)
    assert any(q["provider"] == "github" for q in sw.queries)
    assert any("youtube.com" in q["query"] for q in sw.queries)

    med = build_research_strategy("remimazolam sedation anesthesia trial")
    assert med.domain == ResearchDomain.MEDICAL
    assert any(q["provider"] == "pubmed" for q in med.queries)
    assert "pubmed.ncbi.nlm.nih.gov" in med.portals


def test_researcher_stops_early_when_strong_evidence_found(tmp_path: Path) -> None:
    g_hits = [
        SearchHit(
            title="FastAPI WebSocket memory leak fix",
            url="https://github.com/fastapi/fastapi/issues/123",
            snippet="Disconnect cleanup fixes FastAPI websocket memory leak.",
            source="google",
            query="q",
        ),
        SearchHit(
            title="WebSocket memory leak walkthrough",
            url="https://youtube.com/watch?v=abc",
            snippet="FastAPI websocket memory leak debugging tips.",
            source="google",
            query="q",
        ),
    ]
    so_hits = [
        SearchHit(
            title="FastAPI websocket memory leak on disconnect",
            url="https://stackoverflow.com/questions/999",
            snippet="Ensure WebSocketDisconnect removes client from manager.",
            source="stackoverflow",
            query="q",
        )
    ]
    gh_hits = [
        SearchHit(
            title="Memory leak in websocket broadcast",
            url="https://github.com/fastapi/fastapi/issues/456",
            snippet="Fixed websocket leak by weakref.",
            source="github",
            query="q",
        )
    ]
    providers = {
        "google": FakeProvider("google", [g_hits, []]),
        "stackoverflow": FakeProvider("stackoverflow", [so_hits]),
        "github": FakeProvider("github", [gh_hits]),
    }

    res = run_research(
        "FastAPI websocket memory leak",
        providers=providers,
        home=tmp_path,
        max_rounds=3,
    )
    assert res["round"] == 1  # Stopped early — didn't waste rounds!
    assert res["confidence"] == "high"
    assert len(res["kept_hits"]) >= 3
    assert Path(res["saved_path"]).exists()
    assert "Key Findings" in res["brief_markdown"]


def test_researcher_retries_weak_round_then_caps_at_max_rounds(tmp_path: Path) -> None:
    # Round 1 returns nothing -> retries Round 2 -> gets 2 hits -> stops at Round 2 (medium)
    providers = {
        "google": FakeProvider(
            "google",
            [
                [],
                [],
                [
                    SearchHit("Anesthesia guideline review", "https://pubmed.ncbi.nlm.nih.gov/111/", "Clinical anesthesia guideline", "pubmed", "q"),
                    SearchHit("Perioperative anesthesia trial", "https://pmc.ncbi.nlm.nih.gov/222/", "Anesthesia trial summary", "google", "q"),
                ],
            ],
        ),
        "pubmed": FakeProvider(
            "pubmed",
            [
                [],
                [
                    SearchHit("Anesthesia guideline review", "https://pubmed.ncbi.nlm.nih.gov/111/", "Clinical anesthesia guideline", "pubmed", "q"),
                    SearchHit("Anesthesia dosing safety", "https://pubmed.ncbi.nlm.nih.gov/333/", "Anesthesia dosing safety review", "pubmed", "q"),
                ],
            ],
        ),
        "arxiv": FakeProvider("arxiv", [[]]),
    }
    res = run_research(
        "anesthesia dosing guideline",
        domain=ResearchDomain.MEDICAL,
        providers=providers,
        home=tmp_path,
        max_rounds=3,
    )
    assert res["round"] == 2
    assert res["confidence"] == "medium"

    # Completely empty results must stop cleanly at max_rounds=2 and report gaps honestly
    empty_providers = {
        "google": FakeProvider("google", []),
        "pubmed": FakeProvider("pubmed", []),
        "arxiv": FakeProvider("arxiv", []),
    }
    res_empty = run_research(
        "obscure nonexistent topic xyz",
        domain=ResearchDomain.GENERAL,
        providers=empty_providers,
        home=tmp_path,
        max_rounds=2,
    )
    assert res_empty["round"] == 2
    assert res_empty["confidence"] == "low"
    assert "Do not guess" in res_empty["brief_markdown"]


def test_switch_agent_and_lane_auto_failover(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "build-queue-primary.md").write_text(
        "- [ ] F1 | build | opus:high | Build feature\n", encoding="utf-8"
    )
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.GREENFIELD),
        lanes=[
            LaneConfig(
                name="primary",
                folder=str(repo),
                queue_file="docs/build-queue-primary.md",
                weight="primary",
                agent=AgentName.CLAUDE,
                limit_wait_sec=1,
            )
        ],
    )
    assert cfg.fallback_for(AgentName.CLAUDE, cfg.lanes[0]) == AgentName.GEMINI

    # Simulate Claude hitting a usage limit -> lane immediately fails over to Gemini and succeeds!
    claude_mock = MagicMock()
    claude_mock.find_binary.return_value = "/usr/bin/claude"
    claude_mock.run.return_value = AgentRunResult(
        agent=AgentName.CLAUDE,
        command=["claude"],
        returncode=1,
        stdout="",
        stderr="Error: usage limit reached",
        duration_sec=1.0,
        rate_limited=True,
    )

    gemini_mock = MagicMock()
    gemini_mock.find_binary.return_value = "/usr/bin/gemini"
    gemini_mock.run.return_value = AgentRunResult(
        agent=AgentName.GEMINI,
        command=["gemini"],
        returncode=0,
        stdout="Done cleanly",
        stderr="",
        duration_sec=2.0,
        rate_limited=False,
    )

    def _fake_get_backend(agent: AgentName):
        return claude_mock if agent == AgentName.CLAUDE else gemini_mock

    monkeypatch.setattr("vanilla.lanes.get_backend", _fake_get_backend)

    logs: list[str] = []
    rc = run_lane(cfg, "primary", once=True, home=tmp_path / "home", log_fn=logs.append)
    assert rc == 0
    assert claude_mock.run.call_count == 1
    assert gemini_mock.run.call_count == 1
    assert any("auto-failing over to 'gemini'" in ln for ln in logs)


def test_cli_switch_and_research_plan_and_mcp_tools(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "app"
    proj.mkdir()
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")

    assert runner.invoke(app, ["onboard", "--yes", "--project", str(proj), "--no-ai"]).exit_code == 0

    # Switch globally + all lanes to gemini, then back to claude
    r_sw = runner.invoke(app, ["switch", "gemini", "--all-lanes", "--auto-failover"])
    assert r_sw.exit_code == 0 and "gemini" in r_sw.output

    # Offline research strategy plan via CLI
    r_plan = runner.invoke(app, ["research", "pubmed clinical trial anesthesia", "--plan-only"])
    assert r_plan.exit_code == 0 and "pubmed" in r_plan.output

    # MCP server exposes research_plan and research_topic
    mcp = build_mcp_server(home=home)

    async def _check() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert "research_plan" in names
        assert "research_topic" in names
        plan_out = await mcp.call_tool("research_plan", {"topic": "docker compose healthcheck python"})
        assert "stackoverflow" in str(plan_out)

    asyncio.run(_check())
