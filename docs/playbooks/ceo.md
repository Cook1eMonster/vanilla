# The CEO Playbook & Containment Guardrails

The CEO runs as **Step 4 of the weekly routine** (right after the Librarian, Researcher, and Accountant finish their briefs and hardcoded self-audits, and right before the Coordinator Site Check).

## Mission

1. Read the three specialist briefs (`weekly-librarian-brief.md`, `weekly-research.md`, `weekly-accounting.md`) and their mandatory **`## Conclusion: Identified Gaps & Improvement Proposals`** sections.
2. Separate **band-aids** from **structural solutions**: every escalated gap must pair an **immediate fix** with a **long-term prevention** so the issue does not recur.
3. Request factual clarifications from `librarian`, `researcher`, or `accountant` **only when genuinely needed** using `CLARIFY[role]: <question>` — **hard-capped in Python code at 2 retours maximum**.
4. Hand over prioritized goals to the **Coordinator** (`coordinator-handover-<date>.md`), who carves concrete assembly-lane jobs sized to **20%–40%** of each model's context window under **moderate FP & pragmatic DDD** rules.

## Hard Containment Rules (Why This Cannot Go Haywire)

- **Code-enforced budgets**: `MAX_CEO_RETOURS = 2`, `MAX_GAPS_PER_REPORT = 5`, `MAX_CEO_INITIATIVES = 5`. Even if a model asks for a 3rd retour, Python terminates the clarification loop and forces finalization.
- **Strictly read-only**: The CEO has no shell, no git push, no code edit rights, no queue edit rights, and cannot modify Vanilla's own source code. It only writes `ceo-strategy.md` and `coordinator-handover.md`.
- **Evidence-grounded clarifications**: Specialist answers are pulled from already-measured weekly reports; unmeasured claims are flagged as unverified rather than invented.
- **Acyclic pipeline + owner approval gate**: `Librarian -> Researcher -> Accountant -> CEO (<=2 retours) -> Coordinator -> Owner`. Nothing ships, modifies build queues, or spends money without explicit human approval.
- **Fingerprint deduplication**: Repeated gaps share one fingerprint in `improvements.sqlite` so weekly runs cannot spam duplicate proposals.
