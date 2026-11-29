"""Governance, Containment Guardrails, Hardcoded Self-Audit, and The CEO.

Containment invariants enforced in Python code (never left to prompts alone):
  1. MAX_CEO_RETOURS = 2        — Hard ceiling on CEO <-> specialist clarification rounds.
  2. MAX_GAPS_PER_REPORT = 5    — Keeps self-audits crisp and prevents proposal spam.
  3. MAX_CEO_INITIATIVES = 5    — Prevents unfocused strategy sprawl.
  4. Evidence + Dual Fix        — Every gap requires real evidence, an immediate fix, AND a
                                  structural prevention so the problem does not recur.
  5. Fingerprint deduplication  — Gaps persist into `improvements.sqlite` by fingerprint so
                                  weekly runs never endlessly re-propose the same item.
  6. Read-only CEO authority    — The CEO writes ONLY strategy & Coordinator handover files;
                                  never edits app code, queue files, or Vanilla's own source.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vanilla.agents.base import AgentRunRequest, RunMode
from vanilla.agents.registry import get_backend
from vanilla.config import AgentName, VanillaConfig, vanilla_home
from vanilla.messages import DATA_NOTICE, extract_blocks, one_line, strip_blocks, tagged
from vanilla.observer import add_improvement, ledger_db_path

# Hardcoded containment ceilings (enforced by Python control flow, never overridable above cap)
MAX_CEO_RETOURS = 2
MAX_GAPS_PER_REPORT = 5
MAX_CEO_INITIATIVES = 5

CONCLUSION_HEADING = "## Conclusion: Identified Gaps & Improvement Proposals"
CLARIFY_RE = re.compile(
    r"^\s*CLARIFY\[(librarian|researcher|accountant)\]\s*:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass
class GapProposal:
    role: str  # librarian | researcher | accountant
    fingerprint: str
    problem: str
    evidence: str
    immediate_fix: str
    structural_prevention: str
    category: str = "workflow"


def persist_and_render_gaps(
    role: str,
    gaps: list[GapProposal],
    *,
    home: Path | None = None,
    persist: bool = True,
    rep_dir: Path | None = None,
) -> str:
    """Render the mandatory hardcoded self-audit conclusion and persist gaps to the ledger.

    With `rep_dir`, the same findings are also written beside the report as JSON, which is what
    the CEO step reads. The Markdown is for people; nothing downstream parses it.
    """
    bounded = gaps[:MAX_GAPS_PER_REPORT]
    l_db = ledger_db_path(home or vanilla_home())
    if rep_dir is not None:
        rep_dir.mkdir(parents=True, exist_ok=True)
        gaps_sidecar_path(rep_dir, role).write_text(
            json.dumps([asdict(g) for g in bounded], indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    lines = ["", CONCLUSION_HEADING, ""]
    if not bounded:
        lines.append(
            f"- No operational gaps detected in this week's `{role}` run. "
            "(Self-audit completed cleanly; no band-aid or structural fix required.)"
        )
        return "\n".join(lines) + "\n"

    for idx, g in enumerate(bounded, start=1):
        if persist:
            add_improvement(
                title=f"[{role}] {g.problem}",
                description=f"Immediate fix: {g.immediate_fix} | Structural prevention: {g.structural_prevention}",
                source="observer",
                category=g.category,
                evidence=g.evidence,
                recommendation=g.structural_prevention,
                fingerprint=g.fingerprint,
                status="proposed",
                db_path=l_db,
            )
        lines += [
            f"{idx}. **Gap:** {g.problem}",
            f"   - **Evidence:** {g.evidence}",
            f"   - **Immediate fix (now):** {g.immediate_fix}",
            f"   - **Structural prevention (so it does not recur):** {g.structural_prevention}",
        ]
    return "\n".join(lines) + "\n"


def detect_librarian_gaps(health_md: str, repo_configured: bool) -> list[GapProposal]:
    """Deterministic self-audit for the weekly Head Librarian."""
    gaps: list[GapProposal] = []
    if not repo_configured:
        gaps.append(
            GapProposal(
                role="librarian",
                fingerprint="gap:librarian:no-project",
                problem="No project repository is configured for the Librarian",
                evidence="cfg.project is None",
                immediate_fix="Run `vanilla onboard` to attach a project repository.",
                structural_prevention="Enforce project path validation in `vanilla doctor` before scheduling weekly jobs.",
                category="workflow",
            )
        )
        return gaps

    m_crlf = re.search(r"CRLF line endings \((\d+)\)", health_md)
    if m_crlf and int(m_crlf.group(1)) > 0:
        n = int(m_crlf.group(1))
        gaps.append(
            GapProposal(
                role="librarian",
                fingerprint="gap:librarian:crlf",
                problem=f"{n} non-script file(s) committed with CRLF line endings",
                evidence=f"health.md reports {n} CRLF files",
                immediate_fix="Normalize affected files to LF in a formatting-only housekeeping PR.",
                structural_prevention="Add `.gitattributes` with `* text=auto eol=lf` and a CI line-ending check so CRLF cannot re-enter.",
                category="workflow",
            )
        )

    m_broken = re.search(r"Possibly broken paths in Markdown \((\d+)\)", health_md)
    if m_broken and int(m_broken.group(1)) > 0:
        n = int(m_broken.group(1))
        gaps.append(
            GapProposal(
                role="librarian",
                fingerprint="gap:librarian:broken-doc-paths",
                problem=f"{n} broken file reference(s) found in Markdown docs",
                evidence=f"health.md lists {n} missing referenced paths",
                immediate_fix="Update or remove stale paths in the weekly Head Librarian docs PR.",
                structural_prevention="Add a lightweight doc-link check to the project's CI workflow so renamed files fail PR checks immediately.",
                category="search",
            )
        )

    m_large = re.search(r"Large files > 500 KB \((\d+)\)", health_md)
    if m_large and int(m_large.group(1)) > 0:
        n = int(m_large.group(1))
        gaps.append(
            GapProposal(
                role="librarian",
                fingerprint="gap:librarian:large-files",
                problem=f"{n} oversized file(s) (>500 KB) present in repository",
                evidence=f"health.md lists {n} files > 500 KB",
                immediate_fix="Audit whether oversized files are generated artifacts or stray binaries and relocate/ignore them.",
                structural_prevention="Add a max-file-size pre-commit / CI guardrail and exclude generated folders in Librarian skip rules.",
                category="search",
            )
        )
    return gaps


def detect_researcher_gaps(
    *,
    skip_network: bool,
    vuln_findings: list[str],
    stack: list[str],
    context_checked: bool,
) -> list[GapProposal]:
    """Deterministic self-audit for the weekly Researcher."""
    gaps: list[GapProposal] = []
    if skip_network:
        gaps.append(
            GapProposal(
                role="researcher",
                fingerprint="gap:researcher:offline-run",
                problem="Weekly Researcher ran with external network search disabled",
                evidence="skip_network=True",
                immediate_fix="Run `vanilla routine research` with network access to refresh CVEs and model context windows.",
                structural_prevention="Verify workstation/CI network connectivity before the scheduled weekly cron window.",
                category="workflow",
            )
        )
    if not stack:
        gaps.append(
            GapProposal(
                role="researcher",
                fingerprint="gap:researcher:empty-stack",
                problem="Project tech stack is empty, limiting targeted CVE and release research",
                evidence="cfg.project.stack is empty",
                immediate_fix="Populate `project.stack` in `~/.vanilla/config.yaml` (or re-run project inspection).",
                structural_prevention="Auto-refresh `project.stack` from manifest files (`pyproject.toml`, `package.json`) on index refresh.",
                category="search",
            )
        )
    if any("[HIGH]" in f or "[CRITICAL]" in f for f in vuln_findings):
        gaps.append(
            GapProposal(
                role="researcher",
                fingerprint="gap:researcher:high-cve",
                problem="Open HIGH or CRITICAL dependency vulnerabilities detected",
                evidence="Dependabot/audit scan reported HIGH/CRITICAL alert(s)",
                immediate_fix="Queue a high-priority dependency patch item at the top of the primary lane.",
                structural_prevention="Enable automated Dependabot security PRs and fail CI on critical audit advisories.",
                category="workflow",
            )
        )
    if not context_checked:
        gaps.append(
            GapProposal(
                role="researcher",
                fingerprint="gap:researcher:context-check-disabled",
                problem="Weekly AI model context-window verification is disabled",
                evidence="weekly_routine.research_check_context_windows=False",
                immediate_fix="Verify current Claude/Gemini context limits manually and update `metrics.model_context_windows`.",
                structural_prevention="Keep `research_check_context_windows: true` so 20%-40% lane sizing budgets never go stale.",
                category="sizing",
            )
        )
    return gaps


def detect_accountant_gaps(summary: dict[str, Any]) -> list[GapProposal]:
    """Deterministic self-audit for the weekly Accountant."""
    gaps: list[GapProposal] = []
    status = summary.get("budget_status", "")
    cur = summary.get("currency", "USD")

    if status in ("OVER BUDGET", "APPROACHING LIMIT"):
        gaps.append(
            GapProposal(
                role="accountant",
                fingerprint=f"gap:accountant:budget-{status.lower().replace(' ', '-')}",
                problem=f"Monthly spend is {status} ({summary['budget_used_pct']}% used, projected {summary['projected_budget_pct']}%)",
                evidence=f"current={cur} {summary['current_month_spend']}, projected={cur} {summary['estimated_month_end_spend']}, budget={cur} {summary['monthly_budget']}",
                immediate_fix="Pause non-essential accessory lanes and review variable expenses for the rest of the month.",
                structural_prevention="Route simple docs/check items to lighter models/efforts and enforce weekly budget alerts in the Coordinator brief.",
                category="model",
            )
        )
    if not summary.get("weekly_allowances"):
        gaps.append(
            GapProposal(
                role="accountant",
                fingerprint="gap:accountant:missing-allowance",
                problem="No weekly subscription allowance reading recorded yet",
                evidence="allowance_snapshots table is empty",
                immediate_fix="Log current Claude/Gemini allowance % via `vanilla account log-allowance <provider> <pct>`.",
                structural_prevention="Prompt for a 5-second allowance check during Coordinator checkpoints so failover can be planned proactively.",
                category="workflow",
            )
        )
    actions = summary.get("actions") or {}
    if float(actions.get("billable_overage_minutes") or 0) > 0:
        gaps.append(
            GapProposal(
                role="accountant",
                fingerprint="gap:accountant:actions-overage",
                problem=f"GitHub Actions exceeded free tier by {actions['billable_overage_minutes']} minutes ({cur} {actions['overage_cost']})",
                evidence=f"hosted_minutes={actions['hosted_minutes']}, included={actions['included_minutes']}",
                immediate_fix="Cancel redundant superseded CI runs and avoid triggering heavy jobs on docs-only PRs.",
                structural_prevention="Add path filters (`paths-ignore: ['docs/**', '*.md']`) and concurrency cancellation to `.github/workflows/ci.yml` or move heavy CI to a self-hosted runner.",
                category="workflow",
            )
        )
    return gaps


CLARIFY_ROLES: tuple[str, ...] = ("librarian", "researcher", "accountant")
MAX_CLARIFICATIONS_PER_RETOUR = 3
MAX_CLARIFY_QUESTION_CHARS = 300
STRATEGY_TAG = "strategy"


def parse_clarification_requests(text: str) -> list[tuple[str, str]]:
    """The CEO's bounded questions to a specialist, as (role, question).

    The CEO writes `<clarify_librarian>question</clarify_librarian>` (one tag per role). Also
    understood: `<clarify role="librarian">`, and the older `CLARIFY[librarian]: question` line.
    A question for an unknown role, or an empty one, is dropped rather than guessed at.
    """
    out: list[tuple[str, str]] = []

    def _add(role: str, question: str) -> None:
        clean = one_line(question, MAX_CLARIFY_QUESTION_CHARS)
        if role in CLARIFY_ROLES and clean and (role, clean) not in out:
            out.append((role, clean))

    for role in CLARIFY_ROLES:
        for block in extract_blocks(text or "", f"clarify_{role}"):
            _add(role, block.body)
    for block in extract_blocks(text or "", "clarify"):
        _add(block.attrs.get("role", "").strip().lower(), block.body)
    for role, question in CLARIFY_RE.findall(text or ""):
        _add(role.lower(), question)
    return out[:MAX_CLARIFICATIONS_PER_RETOUR]


def _final_strategy_text(response: str) -> str:
    """What the CEO meant as its strategy: the `<strategy>` block if it wrote one, else the whole
    reply with every clarification request removed."""
    blocks = [b.body for b in extract_blocks(response or "", STRATEGY_TAG) if b.body.strip()]
    text = blocks[-1] if blocks else (response or "")
    for name in ("clarify", *(f"clarify_{role}" for role in CLARIFY_ROLES)):
        text = strip_blocks(text, name)
    return "\n".join(ln for ln in text.splitlines() if not CLARIFY_RE.match(ln)).strip()


def gaps_sidecar_path(rep_dir: Path, role: str) -> Path:
    return rep_dir / f"gaps-{role}.json"


def load_role_gaps(rep_dir: Path, role: str, report_text: str) -> list[dict[str, str]]:
    """A role's findings for the CEO, as data.

    Read from the JSON written beside the report. Only when that file is absent or unreadable
    (an older report, or a conclusion an agent wrote by hand) is the Markdown parsed instead.
    """
    sidecar = gaps_sidecar_path(rep_dir, role)
    if sidecar.is_file():
        try:
            raw = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, list):
            gaps: list[dict[str, str]] = []
            for item in raw[:MAX_GAPS_PER_REPORT]:
                if not isinstance(item, dict) or not str(item.get("problem") or "").strip():
                    continue
                gaps.append(
                    {
                        "gap": str(item["problem"]).strip(),
                        "evidence": str(item.get("evidence") or "").strip(),
                        "immediate_fix": str(item.get("immediate_fix") or "").strip(),
                        "structural_prevention": str(item.get("structural_prevention") or "").strip(),
                    }
                )
            return gaps
    return _extract_gap_blocks(report_text)


def _answer_clarification_deterministically(
    role: str,
    question: str,
    report_texts: dict[str, str],
) -> str:
    """Grounded read-only specialist lookup against that role's already-measured weekly report."""
    source_text = report_texts.get(role, "")
    if not source_text:
        return f"[{role}] No weekly report available to answer: {question}"
    q_words = {w for w in re.findall(r"[a-z0-9_]+", question.lower()) if len(w) >= 4}
    matched = [
        ln.strip()
        for ln in source_text.splitlines()
        if ln.strip() and any(w in ln.lower() for w in q_words)
    ]
    if not matched:
        return (
            f"[{role}] Report contains no additional measured facts beyond the brief for: '{question}'. "
            "Do not invent details; mark as unverified if needed."
        )
    return f"[{role}] Measured facts from this week's report:\n" + "\n".join(f"  - {m[:200]}" for m in matched[:5])


def _extract_gap_blocks(report_text: str) -> list[dict[str, str]]:
    """Parse structured gap entries from the hardcoded conclusion section of a report."""
    if CONCLUSION_HEADING not in report_text:
        return []
    tail = report_text.split(CONCLUSION_HEADING, 1)[1]
    items: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in tail.splitlines():
        m_gap = re.match(r"^\d+\.\s+\*\*Gap:\*\*\s*(.+)$", line.strip())
        if m_gap:
            if cur:
                items.append(cur)
            cur = {"gap": m_gap.group(1).strip()}
        elif cur:
            for key, prefix in (
                ("evidence", "- **Evidence:**"),
                ("immediate_fix", "- **Immediate fix (now):**"),
                ("structural_prevention", "- **Structural prevention (so it does not recur):**"),
            ):
                if line.strip().startswith(prefix):
                    cur[key] = line.strip()[len(prefix):].strip()
    if cur:
        items.append(cur)
    return items


def run_ceo_review(
    cfg: VanillaConfig,
    rep_dir: Path,
    *,
    skip_agent: bool = False,
    agent_override: AgentName | None = None,
    max_retours: int = MAX_CEO_RETOURS,
    home: Path | None = None,
    llm_fn: Callable[[str, int], str] | None = None,
) -> dict[str, Any]:
    """Step 4 of the weekly routine: The CEO reviews Librarian, Researcher, and Accountant reports,
    runs at most `MAX_CEO_RETOURS` (hard-capped at 2) bounded clarifications, drafts a long-term
    root-cause strategy (no band-aids), and hands over actionable goals to the Coordinator.
    """
    resolved_home = home or vanilla_home()
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    rep_dir.mkdir(parents=True, exist_ok=True)
    # Enforce hard ceiling in Python code regardless of caller argument
    retour_cap = max(0, min(MAX_CEO_RETOURS, max_retours))

    report_files = {
        "librarian": [rep_dir / "weekly-librarian-brief.md", rep_dir / "health.md"],
        "researcher": [rep_dir / "weekly-research.md"],
        "accountant": [rep_dir / "weekly-accounting.md"],
    }
    report_texts: dict[str, str] = {}
    missing_reports: list[str] = []
    missing_conclusions: list[str] = []

    for role, candidates in report_files.items():
        found = next((p for p in candidates if p.exists()), None)
        if not found:
            missing_reports.append(role)
            report_texts[role] = ""
        else:
            txt = found.read_text(encoding="utf-8", errors="replace")
            report_texts[role] = txt
            if CONCLUSION_HEADING not in txt:
                missing_conclusions.append(role)

    # Collect all grounded gaps across the three specialist teams
    all_gaps: list[tuple[str, dict[str, str]]] = []
    for role in ("librarian", "researcher", "accountant"):
        for g in load_role_gaps(rep_dir, role, report_texts[role]):
            all_gaps.append((role, g))

    # Optional deterministic pre-flight: hardware & software changes found by the weekly system check.
    system_report = rep_dir / "weekly-system-check.md"
    system_text = system_report.read_text(encoding="utf-8", errors="replace") if system_report.exists() else ""
    for g in load_role_gaps(rep_dir, "system", system_text):
        all_gaps.append(("system", g))

    # Bounded clarification loop: HARD-CAPPED at `retour_cap <= 2`
    retours_used = 0
    clarification_log: list[dict[str, str]] = []
    llm_strategy_text = ""

    if not skip_agent:
        agent_name = agent_override or cfg.user.primary_agent
        backend = get_backend(agent_name) if llm_fn is None else None
        transcript = ""

        # Round 0 (initial draft) + up to `retour_cap` (max 2) clarification retours
        for turn in range(retour_cap + 1):
            remaining = retour_cap - turn
            clarify_rule = (
                "If you genuinely need a factual clarification before finalizing, ask the specialist with one tag per "
                "question: <clarify_librarian>one concise question</clarify_librarian>, <clarify_researcher>...</clarify_researcher> "
                f"or <clarify_accountant>...</clarify_accountant> (at most {MAX_CLARIFICATIONS_PER_RETOUR}; {remaining} retour(s) left)."
                if remaining > 0
                else "FINAL TURN: Clarification budget exhausted (2/2 retours used). Do NOT ask further questions; finalize the strategy and Coordinator handover now."
            )
            prompt = (
                f"{cfg.tools.core_instruction}\n"
                "You are the CEO of this personal AI factory. You are strictly READ-ONLY on code and queues.\n"
                "Review the three weekly specialist reports below (Librarian, Researcher, Accountant).\n"
                "Draft a concise long-term strategy (at most 5 initiatives) that pairs every immediate fix with "
                "a permanent structural prevention (never just band-aids), aligned with moderate FP & pragmatic DDD "
                f"and {int(cfg.metrics.context_target_low*100)}%-{int(cfg.metrics.context_target_high*100)}% context budgets.\n"
                f"{clarify_rule}\n"
                f"Put your final strategy inside <{STRATEGY_TAG}>...</{STRATEGY_TAG}>.\n\n"
                f"{DATA_NOTICE}\n\n"
                f"{tagged('librarian_report', report_texts['librarian'][:3000])}\n\n"
                f"{tagged('researcher_report', report_texts['researcher'][:3000])}\n\n"
                f"{tagged('accountant_report', report_texts['accountant'][:3000])}\n\n"
                + (f"{tagged('system_check_report', system_text[:2000])}\n\n" if system_text else "")
                + (f"{tagged('clarifications_so_far', transcript)}\n" if transcript else "")
            )
            if llm_fn is not None:
                response = llm_fn(prompt, turn)
            else:
                res = backend.run(  # type: ignore[union-attr]
                    AgentRunRequest(
                        prompt=prompt,
                        cwd=rep_dir,
                        mode=RunMode.READ_ONLY,
                        session_name=f"ceo-turn-{turn}",
                        log_file=rep_dir / f"ceo-agent-turn-{turn}.log",
                    )
                )
                response = res.stdout.strip() if res.ok else ""

            requests = parse_clarification_requests(response)
            if requests and turn < retour_cap:
                retours_used += 1
                for role, q in requests:
                    ans = _answer_clarification_deterministically(role, q, report_texts)
                    clarification_log.append(
                        {"retour": str(retours_used), "role": role, "question": q, "answer": ans}
                    )
                    transcript += f"Retour {retours_used} -> {role}: {q}\n{ans}\n\n"
                continue

            # Keep the strategy; drop any clarification request the final turn still tried to emit.
            llm_strategy_text = _final_strategy_text(response)
            break

    # Build deterministic CEO Strategy Brief (always grounded, never empty)
    top_gaps = all_gaps[:MAX_CEO_INITIATIVES]
    strategy_lines = [
        f"# CEO Weekly Strategy — {date_str}",
        "",
        "- **Specialists reviewed:** Librarian, Researcher, Accountant"
        + (f" (missing: {', '.join(missing_reports)})" if missing_reports else " (all 3 present)"),
        f"- **Clarification retours used:** {retours_used} / {retour_cap} (hard cap enforced by harness)",
        f"- **Grounded gaps escalated:** {len(all_gaps)} (prioritizing top {len(top_gaps)})",
    ]
    if missing_conclusions:
        strategy_lines.append(
            f"- **Audit warning:** Missing mandatory self-audit conclusion in: {', '.join(missing_conclusions)}"
        )

    if llm_strategy_text:
        strategy_lines += ["", "## Executive Strategy (CEO)", llm_strategy_text]

    strategy_lines += ["", "## Structural Initiatives (Immediate Fix + Permanent Prevention)"]
    if not top_gaps:
        strategy_lines.append(
            "- No structural gaps escalated this week. Focus assembly lanes on planned product backlog."
        )
    else:
        for idx, (role, g) in enumerate(top_gaps, start=1):
            strategy_lines += [
                f"{idx}. **[{role}] {g.get('gap', '')}**",
                f"   - *Evidence:* {g.get('evidence', 'see specialist report')}",
                f"   - *Immediate fix:* {g.get('immediate_fix', 'not specified')}",
                f"   - *Long-term prevention:* {g.get('structural_prevention', 'not specified')}",
            ]

    if clarification_log:
        strategy_lines += ["", "## Bounded Clarification Log"]
        for entry in clarification_log:
            strategy_lines.append(
                f"- **Retour {entry['retour']} → `{entry['role']}`:** {entry['question']}  \n  {entry['answer']}"
            )

    strategy_md = "\n".join(strategy_lines) + "\n"

    # Build Coordinator Handover (translates CEO goals into assembly-lane job directives)
    lo_pct = int(round(cfg.metrics.context_target_low * 100))
    hi_pct = int(round(cfg.metrics.context_target_high * 100))
    handover_lines = [
        f"# CEO → Coordinator Handover — {date_str}",
        "",
        "## Mission for the Coordinator",
        f"- Carve the structural initiatives below into concrete assembly-lane queue items sized to **{lo_pct}%–{hi_pct}%** of each model's verified context window.",
        "- Enforce **moderate FP & pragmatic DDD** (domain-named modules, small pure functions, no ceremony).",
        "- Present the proposed queue additions to the owner for approval before modifying any build-queue file.",
        "",
        "## Priority Objectives from CEO",
    ]
    if not top_gaps:
        handover_lines.append("- No new structural remediation required; continue current product roadmap.")
    else:
        for idx, (role, g) in enumerate(top_gaps, start=1):
            handover_lines.append(
                f"{idx}. **[{role}]** Immediate: {g.get('immediate_fix', '')} — Long-term build goal: {g.get('structural_prevention', '')}"
            )

    handover_md = "\n".join(handover_lines) + "\n"

    reports_root = resolved_home / "reports"
    reports_root.mkdir(parents=True, exist_ok=True)
    strat_file = rep_dir / "ceo-strategy.md"
    handover_file = rep_dir / "coordinator-handover.md"
    strat_file.write_text(strategy_md, encoding="utf-8")
    handover_file.write_text(handover_md, encoding="utf-8")

    dated_strat = reports_root / f"ceo-strategy-{date_str}.md"
    dated_handover = reports_root / f"coordinator-handover-{date_str}.md"
    shutil.copyfile(strat_file, dated_strat)
    shutil.copyfile(handover_file, dated_handover)

    return {
        "strategy_path": str(dated_strat),
        "handover_path": str(dated_handover),
        "retours_used": retours_used,
        "retour_cap": retour_cap,
        "gaps_count": len(all_gaps),
        "clarifications": clarification_log,
    }
