# Vanilla for Normal Humans (No Coding Background Needed)

You do **not** need to be a software engineer to build and maintain real software. Vanilla was designed by a doctor so that **even a 9-year-old** — or anyone who has never used a terminal or GitHub — can build apps with **Claude Code**, **Gemini CLI**, and **Antigravity**, and keep them healthy once real people start using them.

---

## 1. The 5 Words That Sound Scary (But Aren't)

- **Terminal**: Just a text-message box where you type short instructions to your computer instead of clicking menus.
- **Git**: An unlimited "Undo / Time Machine" for your project folder. Every **commit** is like a video-game save point.
- **GitHub**: Cloud storage with history for your project. A **Pull Request (PR)** is your AI showing you its changes and proving all automatic tests passed before anything joins your main app.
- **CI/CD**: A robot safety inspector on GitHub that automatically tests every Pull Request so bugs can't quietly sneak in.
- **MCP**: A standard plug-in cable that gives Claude, Gemini, and Antigravity exact tools (Vanilla's Clock, Calculator, Librarian, Researcher, Accountant, and Production Ops).

Stuck on any other word? Just run:

```bash
vanilla explain                  # see every term in plain English
vanilla explain "pull request"   # explain one term
```

Or during `vanilla onboard`, type **`? what is sentry`** at any prompt.

---

## 2. How to Start from Zero (3 Steps)

1. **Install Vanilla & run onboarding:**
   ```bash
   git clone https://github.com/Cook1eMonster/vanilla.git
   cd vanilla
   uv sync
   uv run vanilla onboard
   ```
   Onboarding walks through **14 unskippable steps in two phases**: first a quick 3-step non-agentic form (your name, age, `noob`/`normal`/`pro` level — switchable anytime with `vanilla level`, primary AI choice, and Anthropic/Google sign-in where 1 provider is enough to start), then AI superpowers unlock for the remaining 11 conversational steps (hardware check, reliable tool installs, GitHub, lanes, budget, and weekly autopilot).

   Then put Vanilla on your Desktop, once:
   ```bash
   uv run vanilla shortcut
   ```
   From now on, **double-click the Vanilla shortcut** to start. It tells you when a newer Vanilla is available (type `update` to get it), starts Docker for you, and opens your cockpit.

2. **Design & Build Your App (One or Many Projects):**
   - **Check your cockpit anytime:** `vanilla dash` shows your active project, AI, PC auto-throttle, and next command on one screen.
   - **Juggle multiple projects cleanly:** `vanilla projects add /path/to/second-app` and `vanilla projects use second-app`. Every repo keeps its own separate Librarian library, lanes, mockups, and Coordinator inbox — nothing ever mixes between projects!
   - **Explore & Design in Vanilla Studio (`vanilla home`):** Decide your main goal, list desired features, and agree on a reasonable MVP (`vanilla studio blueprint`).
   - **Get UI inspiration without tab overload:** `vanilla design inspire dashboard` shows **at most 3 curated sites** (Dribbble + 2 topic-matched picks).
   - **Visual mockups & animations in your browser (not just terminal text):** Drop numbered images (`01.png`, `02.png`, `03.png`...) in a folder, describe the motion you want, and run `vanilla design mockup ... --serve`. Click the link in your terminal to open a **Figma-style canvas** where you can move/resize blocks, sketch, drop numbered comment pins, preview your animation, and click **"Save Feedback for Agent"** whenever you're ready.
   - **See the Roadmap & Kanban Board:** `vanilla studio board --serve` shows every OpenSpec handoff, queued lane task, and shipped item.
   - **Press Go (`vanilla go`):** Runs your build lanes from start until an executive decision needs your input. (There is also an opt-in `vanilla go --autopilot` — *not recommended* — where the Coordinator makes non-destructive Swiss-clock & modern-UI choices and notifies you when finished, while still never spending money or deleting data.)
   - Switch between **Claude** and **Gemini** anytime with one command (`vanilla switch gemini` / `vanilla switch claude`) if one runs low on allowance — or let auto-failover switch for you.
   - Use **Antigravity** alongside Claude & Gemini: Vanilla generates `~/.vanilla/generated/ANTIGRAVITY.md` and `antigravity-mcp.json`.

3. **Keep your computer & app healthy without becoming a DevOps engineer:**
   - **One-command hardware benchmark, Gaming Mode auto-throttle & software upkeep:**
     ```bash
     vanilla benchmark --save       # test your CPU/GPU/disk speed & pick the sharpest Librarian stack
     vanilla top                    # built-in Task Manager: CPU, RAM, GPU, top processes & PC diagnostics
     vanilla runners plan --save    # size local Docker GitHub Actions runners for your PC ($0 CI bills)
     vanilla runners schedule       # set up a light hourly auto-throttle check (uses Haiku / Flash-Lite only if needed)
     vanilla runners hourly         # disable/re-enable Docker runners for gaming & run cheap-model PC triage
     vanilla resources pause        # instant Gaming Mode standstill (pauses lanes + Docker runners)
     vanilla resources resume       # let background lanes resume when you're done gaming
     vanilla maintain               # check disk, RAM, GPU, Docker, CLIs, Librarian shelves
     vanilla maintain --apply       # safely refresh indexes and reference shelves
     ```
   - **Growing into a real, mature app (Sentry, Resend, Dependabot, Domain & HTTPS):**
     ```bash
     vanilla ops status                  # see what's ready vs missing in plain English
     vanilla ops setup dependabot --apply # turn on automatic weekly security updates
     vanilla ops setup ci --apply         # turn on automatic PR safety tests
     vanilla ops setup sentry             # crash alerts (agent wires code; you paste 1 key)
     vanilla ops setup resend             # app emails (agent wires code & DNS checklist)
     vanilla ops setup domain             # buy your own domain at cost; agent handles DNS/HTTPS
     ```
   - **Weekly 5-step autopilot** (`vanilla routine weekly`):
     Head Librarian → Researcher (CVEs, stack updates, AI context limits) → Accountant (monthly budget & Actions minutes) → CEO (long-term root-cause fixes, hard-capped at 2 clarifications) → Coordinator (1-page Executive Brief with simple Yes/No decisions for you).

---

## 3. What Stays Safely in YOUR Hands (and How Vanilla Protects You)

Vanilla's agents handle the technical setup, tests, docs, and maintenance — and follow our [Do No Harm commitment](../ETHICS.md):
- **Automatic Secret & PII Leak Guard:** Run `vanilla safety check --strict` anytime, install automatic Git commit/push blocking with `vanilla safety install-hook`, and let `vanilla go` + the weekly `vanilla routine research` scan verify that no API keys, passwords, `.env` files, phone numbers, emails, or real medical/personal data ever reach GitHub.
- **Private-by-Default GitHub Repos:** Always create new repos with `--private` (`gh repo create my-app --private`) until you explicitly decide to share them.
- **You always stay in control of:**
  - Buying your domain name & holding your own billing accounts (so you legally own everything)
  - Approving releases, destructive deletes, and budget changes
  - Pausing any build lane immediately (just drop a file named `STOP-CHAIN` in its folder)
