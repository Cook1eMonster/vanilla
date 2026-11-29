# The Accountant Playbook

Vanilla's fourth pillar alongside the **Librarian**, **Researcher**, and **Coordinator**. Runs as **Step 3 of the weekly routine** (right after the Researcher, feeding into the Coordinator Site Check) and on demand via `vanilla account report` or MCP (`accounting_report`).

## What the Accountant Measures

1. **Monthly budget & status**: `ON TRACK`, `APPROACHING LIMIT (>=80%)`, or `OVER BUDGET`.
2. **Fixed subscriptions**: Claude, Gemini, GitHub, cloud, or other monthly plans.
3. **Variable expenses & month-end projection**: Logged variable costs + GitHub Actions overages + optional API token costs, projected linearly from exact calendar days elapsed.
4. **GitHub Actions minutes**: Hosted minutes vs included free tier (and self-hosted minutes at \$0/min).
5. **AI token usage**: Exact measured run counts and output tokens from `metrics.sqlite`.
6. **Weekly subscription allowances**: Records user-reported weekly allowance % (`vanilla account log-allowance claude 65`) — never fabricates a percentage when a provider does not expose it locally.

## Golden Rule

Every figure is measured or explicitly labeled as a projection/estimate. Never guess a dollar amount, minute count, or allowance percentage.
