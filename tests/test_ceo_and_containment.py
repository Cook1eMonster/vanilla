"""Fast offline tests for hardcoded specialist self-audits, CEO strategy, and the 2-retour hard cap."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from vanilla.config import (
    AccountantConfig,
    ProjectConfig,
    ProjectType,
    SubscriptionEntry,
    VanillaConfig,
)
from vanilla.governance import (
    CONCLUSION_HEADING,
    MAX_CEO_RETOURS,
    run_ceo_review,
)
from vanilla.observer import ledger_db_path, list_improvements
from vanilla.routines import (
    run_head_librarian,
    run_site_check,
    run_weekly_accountant,
    run_weekly_research,
)


def test_all_three_specialists_emit_hardcoded_gaps_and_dual_fixes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "crlf.py").write_bytes(b"x = 1\r\n")
    (repo / "README.md").write_text("See `docs/gone.md`.\n", encoding="utf-8")

    home = tmp_path / "home"
    cfg = VanillaConfig(
        onboarded=True,
        project=ProjectConfig(name="demo", path=str(repo), project_type=ProjectType.GROWTH, stack=[]),
        accountant=AccountantConfig(
            currency="USD",
            monthly_budget=100.0,
            subscriptions=[SubscriptionEntry(name="Claude Max", provider="claude", monthly_cost=120.0)],
        ),
    )

    hl = run_head_librarian(cfg, skip_agent=True, home=home)
    wr = run_weekly_research(cfg, skip_network=True, home=home)
    ac = run_weekly_accountant(cfg, skip_gh=True, home=home)

    for path in (hl, wr, ac):
        text = path.read_text(encoding="utf-8")
        assert CONCLUSION_HEADING in text
        assert "Immediate fix (now):" in text
        assert "Structural prevention (so it does not recur):" in text

    # All discovered gaps were persisted cleanly into the Improvement Ledger
    items = list_improvements(db_path=ledger_db_path(home))
    titles = [it["title"] for it in items]
    assert any("[librarian]" in t for t in titles)
    assert any("[researcher]" in t for t in titles)
    assert any("[accountant]" in t for t in titles)

    # Full CEO + Coordinator Site Check chain works cleanly offline
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir = home / "reports" / date_str
    ceo = run_ceo_review(cfg, rep_dir, skip_agent=True, home=home)
    assert ceo["gaps_count"] >= 3
    assert ceo["retours_used"] == 0
    assert Path(ceo["strategy_path"]).exists()
    assert Path(ceo["handover_path"]).exists()
    handover_txt = Path(ceo["handover_path"]).read_text(encoding="utf-8")
    assert "20%–40%" in handover_txt
    assert "moderate FP & pragmatic DDD" in handover_txt

    sc = run_site_check(cfg, skip_agent=True, home=home)
    assert sc.exists()


def test_ceo_clarification_loop_strictly_hard_capped_at_2_retours(tmp_path: Path) -> None:
    """Even if an adversarial/hallucinating model tries to ask CLARIFY forever, Python stops at 2 retours."""
    home = tmp_path / "home"
    rep_dir = home / "reports" / "2026-11-29"
    rep_dir.mkdir(parents=True)
    (rep_dir / "weekly-librarian-brief.md").write_text(
        f"# Librarian\nCRLF line endings (3)\n\n{CONCLUSION_HEADING}\n1. **Gap:** 3 CRLF files\n"
        "   - **Evidence:** health.md\n"
        "   - **Immediate fix (now):** normalize LF\n"
        "   - **Structural prevention (so it does not recur):** add .gitattributes\n",
        encoding="utf-8",
    )
    (rep_dir / "weekly-research.md").write_text(
        f"# Research\n\n{CONCLUSION_HEADING}\n- No operational gaps detected.\n",
        encoding="utf-8",
    )
    (rep_dir / "weekly-accounting.md").write_text(
        f"# Accounting\nMonthly spend OVER BUDGET\n\n{CONCLUSION_HEADING}\n1. **Gap:** Over budget\n"
        "   - **Evidence:** spend > budget\n"
        "   - **Immediate fix (now):** pause accessory lane\n"
        "   - **Structural prevention (so it does not recur):** route light items to cheaper models\n",
        encoding="utf-8",
    )

    cfg = VanillaConfig(onboarded=True)
    turns_seen: list[int] = []

    def _runaway_ceo(prompt: str, turn: int) -> str:
        turns_seen.append(turn)
        if turn < 2:
            return "CLARIFY[librarian]: How many CRLF files?\nCLARIFY[accountant]: Why are we over budget?"
        # Even if turn 2 STILL emits a CLARIFY line, Python MUST NOT run a 3rd retour!
        return (
            "CLARIFY[researcher]: Keep looping forever!\n"
            "Final strategy: add .gitattributes and route light tasks to cheaper models."
        )

    # Even if caller passes max_retours=99, MAX_CEO_RETOURS=2 hard-caps it!
    res = run_ceo_review(
        cfg,
        rep_dir,
        skip_agent=False,
        max_retours=99,
        home=home,
        llm_fn=_runaway_ceo,
    )
    assert res["retour_cap"] == MAX_CEO_RETOURS == 2
    assert res["retours_used"] == 2
    assert turns_seen == [0, 1, 2]  # Initial + 2 retours = 3 turns total, HARD STOP!
    strat_text = Path(res["strategy_path"]).read_text(encoding="utf-8")
    assert "Clarification retours used:** 2 / 2" in strat_text
    assert "CLARIFY[researcher]" not in strat_text  # stripped cleanly from final strategy
    assert "Final strategy:" in strat_text
