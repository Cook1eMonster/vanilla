# Design: Coordinator-Managed CI/CD and Deploy

- **Status:** Phase 0 is implemented (see section 6.1). Phases 1 to 5 are a draft for owner review.
- **Scope:** How Vanilla lets a novice ship software to the cloud and keep it healthy, with the Coordinator agent running the delivery pipeline.

## 1. Summary

The **Coordinator** becomes the delivery owner. It gains authority to **push directly to `main` and to merge**, and a new unattended "delivery duty" mode in which it integrates finished lane work, keeps CI green, maintains the pipeline definition, and rolls back unhealthy releases.

Three decisions shape everything else:

1. **`main` belongs to the Coordinator; production belongs to the owner.** The Coordinator pushes and merges without asking. Going live still takes one approval from a human.
2. **Verify locally before the push, verify in the cloud after it.** Because a direct push skips pull-request checks, the Coordinator runs the project's checks on the exact tree it is about to push. Cloud CI then runs on `main`, and a red result is reverted.
3. **The hard gate sits in front of production, not in front of `main`.** A release only starts from a commit whose checks passed, and only after the person running Vanilla says yes. That person can be a teenager acting alone.

### Design rule: simple and safe by default

The people running this are teenagers and other novices, and they should be able to manage all of it. So every choice in this design is held to four rules:

1. **Safe without doing anything.** The default is the safe setting. Nobody has to find and flip a switch to be protected.
2. **Risky is opt-in, and says so.** Anything that widens what an agent or a CI job can do is off until turned on, and explains the risk in plain English where it is turned on.
3. **One place to look.** `vanilla delivery status` answers "am I safe?" as a short checklist. A new protection is not done until it appears there.
4. **No new thing to learn unless it removes two.** A new command or setting has to earn its place.

## 2. What exists today

| Capability | State | Where |
|---|---|---|
| Generate a starter CI workflow | Built | [templates.py:194](../../src/vanilla/templates.py) |
| Route CI between cloud and local runners by quota | Built | [local_runners.py:1234](../../src/vanilla/local_runners.py) |
| Run agents through a build queue | Built | [lanes.py:167](../../src/vanilla/lanes.py) |
| Coordinator session | Interactive only; sizes work and waits for the owner | [coordinator.py:17](../../src/vanilla/coordinator.py) |
| Read CI results, react to a red build | Missing | — |
| Integrate finished work into `main` | Missing; no code merges or pushes to `main` | — |
| Deploy anywhere | Missing | only prompt text forbidding silent deploys |
| Protect workflow and deploy files from agents | Declared, not enforced | `owner_gated_paths` at [config.py:252](../../src/vanilla/config.py) is read nowhere |
| Limit what an agent's process can do | Missing | lanes use `--permission-mode auto` ([claude.py:72](../../src/vanilla/agents/claude.py)) and `--yolo` ([gemini.py:49](../../src/vanilla/agents/gemini.py)) |

Today every boundary around CI and deploy is a sentence in a prompt. Section 6.1 fixes that before any push authority is granted.

## 3. Goals and non-goals

**Goals**

1. A user at level `noob` goes from finished code to a live URL with one command and one approval.
2. Finished lane work reaches `main` without the user touching GitHub.
3. A red build is fixed, reverted, or explained in plain English without the user reading a log.
4. The Coordinator can change the pipeline, inside limits that code checks.
5. A bad release rolls back automatically, with no AI in the rollback path.
6. No unattended action spends money, deletes data, or exposes a secret.

**Non-goals for the first version**

- Multi-cloud, Kubernetes, or infrastructure-as-code.
- Database migrations beyond "stop and ask". Schema changes that drop data always need the owner.
- Sandboxing the agent process itself (see section 9).

## 4. Threat model

In priority order:

1. **A well-meaning agent taking a shortcut.** Deleting a failing test, adding `continue-on-error`, or loosening a check to reach green, then pushing it.
2. **A broken `main`.** With direct pushes, a bad commit can land before cloud CI has seen it.
3. **Runaway loops.** Push, fail, revert cycles that burn the weekly allowance or CI minutes.
4. **Prompt injection through delivery inputs.** CI logs, issue text, and dependency changelogs are untrusted text the Coordinator must read.
5. **Secret exposure.** Deploy tokens reaching an agent's context or a log.

It does not defend against an agent that is deliberately adversarial and running as the owner's OS user. Section 9 says what that would take.

## 5. Architecture

```mermaid
flowchart LR
    subgraph Local["User's computer"]
        Tick["delivery tick<br/>(Python, 0 tokens when calm)"]
        Classify["Event classifier<br/>(Python rules)"]
        Coord["Coordinator<br/>delivery duty (headless)"]
        Lane["Build lane agent"]
        PushTool["delivery_push<br/>(local checks, then push)"]
    end
    subgraph GitHub
        Branch["lane branch"]
        Main["main"]
        CI["CI on main"]
        Env["Environments:<br/>preview / production"]
    end
    Host["Hosting target"]
    Owner(["Owner"])

    Lane -->|push| Branch --> Tick
    CI -->|gh run list| Tick --> Classify
    Classify -->|flaky: rerun| CI
    Classify -->|needs judgment| Coord
    Coord -->|queue fix item| Lane
    Coord --> PushTool -->|fast-forward push| Main --> CI
    CI -->|red: revert| PushTool
    CI -->|green| Env -->|deploy job| Host
    Owner -->|approve production| Env
    Host -->|smoke check fails: roll back| Env
    Coord -->|cannot resolve| Owner
```

### Roles

| Role | Writes | Does not |
|---|---|---|
| Build lane | Commits on its own branch and pushes that branch | Push to `main`, touch other lanes, touch gated paths |
| **Coordinator** | **Pushes directly to `main`, merges pull requests**, pushes reverts, queues fix items | Write feature code, force-push, approve production, change secrets or repository settings |
| Owner | Approves production, approves gated changes, answers escalations | Need to read logs or YAML |

The Coordinator still does not build. A failing test is fixed by a lane, on a fix item the Coordinator queues. That keeps its context small, which is the reason the current playbook separates the two.

### Three rings of enforcement

| Ring | Mechanism | Stops |
|---|---|---|
| 1. Prompt | Instructions in `CLAUDE.md` / `GEMINI.md` and the Coordinator prompt | Nothing reliably. Guidance only. |
| 2. Local code | `delivery_push` checks, diff guard, caps, lane pre-push hook | Agent mistakes before they reach GitHub |
| 3. GitHub | No force push or deletion of `main`; production approval; deploy only after green checks; scoped token | Anything rings 1 and 2 missed |

Allowing direct pushes moves one rule out of ring 3. GitHub no longer guarantees that checks ran before a commit reached `main`. That guarantee now comes from ring 2, and ring 3 instead guarantees that **nothing reaches production unless that exact commit passed CI and the owner approved it.**

### New and changed modules

| Module | Change |
|---|---|
| `coordinator.py` | Add `run_delivery_duty()`: a headless, single-event Coordinator run alongside the existing interactive session |
| `delivery.py` (new) | Delivery tick, event classifier, `delivery_push`, `delivery_merge`, `delivery_revert`, freeze, escalation |
| `pipeline.py` (new) | `PipelineSpec` model, YAML renderer, validator, drift check |
| `deploy.py` (new) | `DeployTarget` protocol, release ledger, smoke check, rollback |
| `safety.py` | Diff guard, gated-path enforcement, and a lane pre-push hook |
| `governance.py` | New hard caps as constants beside `MAX_CEO_RETOURS` |
| `mcp_server.py` | New `delivery` tool profile for the Coordinator |

State goes in a new `~/.vanilla/delivery.sqlite`: runs seen, fix attempts per commit, pushes, reverts, releases, and rollbacks. Numbers and identifiers only, consistent with the existing metrics rule.

## 6. Component design

### 6.1 Phase 0: the ground the push authority stands on

1. **Make `main` impossible to rewrite.** `vanilla delivery setup` adds a rule that blocks force pushes to and deletion of the default branch, for every identity including the owner. Every bad push then stays recoverable by a revert.
2. **Give agents a scoped identity.** Agent runs get a narrowly scoped GitHub token through the existing `env_overrides` field ([base.py:43](../../src/vanilla/agents/base.py)) instead of inheriting the owner's `gh` login. It can write code, pull requests and issues, and read Actions. It cannot start or rerun workflows, or change secrets, environments, or repository settings. Reruns of flaky jobs are done by the Python tick under the owner's login, so no agent can start a deploy.
3. **Keep lanes off `main`.** Lane worktrees get a git `pre-push` hook that refuses a push to the default branch, installed the same way as the existing safety hook. It catches mistakes; it is not a security boundary.
4. **Enforce `owner_gated_paths`.** After every agent run, and again inside `delivery_push`, Python matches changed files against the gated globs.
5. **Harden the generated workflow.** The current template has no `permissions:` block and no job timeout. Add `permissions: contents: read`, `timeout-minutes`, and pinned action versions.
6. **Pin the runner image.** `docker_image` defaults to `myoung34/github-runner:latest` ([config.py:456](../../src/vanilla/config.py)). A floating tag on a third-party image that runs the user's CI should be a pinned digest.

**As built**

| Item | Where | How to use it |
|---|---|---|
| 1. Main cannot be rewritten | `delivery.py`: `apply_main_protection` | `vanilla delivery setup --apply` creates a ruleset with the `deletion` and `non_fast_forward` rules on `~DEFAULT_BRANCH`, no bypass |
| 2. Scoped agent identity | `credentials.py`: `agent_git_env` | `vanilla delivery token` stores it; lanes pass it to `gh` and to HTTPS `git` for each agent run |
| 3. Lanes off `main` | `safety.py`: `evaluate_pre_push`, `ensure_lane_push_guard` | Installed automatically before each lane item; acts only while `VANILLA_LANE` is set |
| 4. Gated paths | `safety.py`: `match_gated_paths`; `lanes.py` | Checked after every lane item (`GATED-PATH STOP`) and in the pre-push guard |
| 5. Hardened workflow | `templates.py`: `PINNED_ACTIONS` | New generated workflows get `permissions: contents: read`, a 15-minute timeout, and commit-pinned actions |
| 6. Pinned runner image | `local_runners.py`: `resolve_image_digest` | `vanilla runners pin --pull`; the compose file warns while unpinned |
| 7. CI jobs boxed in (added) | `config.py`: `allow_docker_in_jobs` | Nothing to do: the host Docker socket is no longer mounted into runner containers unless the owner opts in |

`vanilla delivery status` shows all of the above as a checklist. An unknown answer from GitHub counts as not ready.

Differences from the plan above:

- Without a stored token, agents still inherit the owner's login. The token is opt-in, not required.
- The token reaches `git` only for HTTPS remotes. A repo cloned over SSH keeps using the owner's SSH key.
- The default runner image is still a moving tag until the owner runs `vanilla runners pin`. No digest is hardcoded, because any digest shipped in the source would go stale.
- Workflows generated before this change, and Vanilla's own `.github/workflows/ci.yml`, are not rewritten.

### 6.2 Delivery duty: the Coordinator's unattended mode

Today the Coordinator is one interactive session that waits for the owner. Delivery duty adds a second way to run it:

- A **delivery tick** in plain Python runs on the same OS scheduler pattern as `vanilla runners hourly`, and after every lane item. It lists lane branches, pull requests and workflow runs. When nothing changed, it exits having used zero tokens.
- When an event needs judgment, the tick starts **one fresh headless Coordinator run for that one event.** The run reads the `<= 100`-line state file, acts, records the outcome in the state file, and exits.
- Each run is a new session, so delivery work never accumulates context. The interactive session stays free for conversation with the owner.
- Only one delivery run holds the `main` lock at a time, so the Coordinator is the single writer of `main`.
- The tick honours the existing `STOP-CHAIN` file: when it is present, nothing is pushed.

Python classifies each event before any model is involved:

| Event | Handling | Uses the Coordinator |
|---|---|---|
| Quota or billing failure | Existing CI router | No |
| Flaky or infrastructure failure | Rerun failed jobs once | No |
| Lint or format failure | Formatter autofix on the branch | No |
| Workflow fails to parse | Re-render from the pipeline spec | No |
| Lane branch finished | Integration decision | Yes |
| Local checks fail on a lane branch | Queue a fix item on the owning lane | Yes |
| `main` red in cloud CI | Revert (below) | No, unless the revert fails |
| Missing secret or permission | Escalate to the owner | No |

### 6.3 Direct push to `main`

The Coordinator pushes through one MCP tool, `delivery_push(ref)`. It works like this:

1. **Build the exact tree to be pushed.** In a clean temporary worktree, integrate the candidate onto the latest `main`. What gets tested is the result, not the branch.
2. **Run the project's checks locally.** The commands come from the pipeline spec (6.4), so they are the same lint, test and build commands CI runs. The existing auto-throttle applies, so this waits when the user is gaming.
3. **Run the diff guard.** It refuses a diff that:
   - deletes or renames a test file,
   - adds a skip marker (`skip`, `xfail`, `.only`, `it.skip`),
   - adds `|| true` or `continue-on-error`,
   - lowers a coverage or lint threshold.
4. **Check the rest:** no gated path changed, the secret and PII scan is clean, and the diff is under a size limit (proposed: 40 files or 1,500 lines).
5. **Push fast-forward only.** If `main` moved in the meantime, start again from step 1, at most twice. Never force.
6. **Record the push** as awaiting cloud CI.

A refusal returns a plain reason. The Coordinator then queues a fix or escalates. It does not retry the same push.

**After the push.** Cloud CI runs on `main`. The local run covers one operating system on one machine; cloud CI covers the full matrix and a clean environment, so it will sometimes disagree.

**A red `main` is reverted, then fixed.** `delivery_revert` reverts the offending commit and pushes it directly. Python confirms the reverted tree is identical to the last commit known to be green, so the revert needs no local test run and no model. The original work goes back on its lane queue as a fix item.

**Circuit breaker.** After `MAX_AUTO_REVERTS_PER_DAY`, `main` is frozen: the Coordinator stops pushing and escalates. `vanilla delivery freeze` and `unfreeze` do the same by hand.

**When the Coordinator still uses a pull request**

| Case | Why |
|---|---|
| Pipeline and workflow changes | A workflow cannot be verified locally; it has to run in Actions first |
| Anything needing owner approval | The pull request is where the owner approves |
| Dependabot updates | They arrive as pull requests; the Coordinator merges green patch and minor updates with `delivery_merge` |
| Changes over the size limit | Sent to the owner |
| Pull requests from forks | Never integrated automatically |

**Hard caps**, as constants in `governance.py`:

- `MAX_PUSHES_TO_MAIN_PER_DAY = 20`.
- `MAX_AUTO_REVERTS_PER_DAY = 3`, then freeze.
- `MAX_CI_FIX_ATTEMPTS = 2` per lane item before escalating.
- `MAX_DELIVERY_AGENT_RUNS_PER_DAY = 12`.
- `MAX_FLAKY_RERUNS = 1` per run.

When a cap is hit, the Coordinator opens a GitHub issue titled with the existing `Build chain needs your decision` convention, so `check_lane_alerts` ([lanes.py:469](../../src/vanilla/lanes.py)) already surfaces it. The body explains the problem at the user's level.

### 6.4 Pipeline as data

The Coordinator manages the pipeline by changing a typed spec, not by writing YAML.

- `PipelineSpec` lives in the project repo at `.vanilla/pipeline.yaml`, so it travels with the code. It records stack, check commands, OS matrix, runner routing, and deploy targets.
- The same check commands drive both CI and the local run in `delivery_push`. One source keeps the two from drifting apart.
- `pipeline.py` renders `.github/workflows/*.yml` from the spec. Rendered files carry a "generated, do not edit" header and a content hash.
- The Coordinator calls `pipeline_propose` with a structured change from an allowlist: add or change a check command, bump a runtime version, add a matrix entry, add a cache.
- The renderer always emits least-privilege `permissions:`, timeouts, concurrency groups, and pinned actions. It never emits `pull_request_target`, and never routes fork pull requests to self-hosted runners.
- `vanilla pipeline check` compares rendered output with what is on disk and reports drift.
- Allowlisted pipeline changes go through a pull request, and the Coordinator merges it once the new pipeline passes there.

Changes outside the allowlist need the owner: triggers, permissions, secrets, deploy steps, and removing a check.

### 6.5 Deploy

`DeployTarget` is a small protocol in the style of `AgentBackend`: `plan()`, `render_deploy_job()`, `smoke_url()`, `rollback_command()`.

- **Deploys run in GitHub Actions, never from the user's machine.** A sleeping laptop cannot leave a release half done, and credentials stay in GitHub.
- **Deploy jobs depend on the check jobs.** In the generated workflow, a deploy job cannot start unless the checks in the same run passed. This is the gate that replaces pre-merge checks.
- **Two environments.** `preview` deploys automatically from each green commit on `main`. `production` deploys that same commit after the person running Vanilla says yes.
- **Going live is one person's decision.** `vanilla ship` shows the preview link and asks "Put this live?". On yes, Python starts the production workflow for that exact commit, using the owner's own login. No second account and no parent sign-off is involved. Agents cannot do this step, because their token cannot start workflows.
- **Credentials.** `vanilla deploy connect` walks the owner through storing the hosting credential as a GitHub environment secret, read from a hidden prompt and passed straight to `gh secret set`. It is never written to `~/.vanilla/.env` and never enters an agent prompt. Where the host supports it, use GitHub's OIDC federation so no long-lived token exists.
- **Smoke check.** After a deploy, a workflow step requests a health URL and expects success within a timeout.
- **Rollback.** If the smoke check fails, the same workflow redeploys the last release recorded as healthy. No model is involved. The Coordinator then reports what happened and queues the fix.
- **Cost.** Every target declares whether it can incur charges. A target without a hard spending cap cannot be used in autopilot. Deploy costs are logged to the Accountant.

**First target: static sites on GitHub Pages.** It needs no new account, no payment card, and no stored token, which fits the youngest users. A second target for apps with a server follows in Phase 5.

### 6.6 Running it afterwards

- **While the computer is on:** the delivery tick watches lane branches, CI on `main`, and Dependabot updates.
- **While it is off:** nothing is pushed, because pushing needs the local check run. A small scheduled "sentinel" workflow checks the health URL and opens an issue on failure. On a private repo each run bills at least one minute, so hourly checks cost about 720 minutes a month and a daily check about 30. Default to daily and let the Accountant show the cost of going faster.
- **Errors in production:** Sentry issues become lane queue items through the existing ops guide flow.
- **Weekly routine:** add a delivery section to the weekly brief with push count, revert count, deploy count, CI pass rate, and time from red to green.

### 6.7 What the novice sees

Three additions to the "Everyday Cockpit" panel in [cli.py](../../src/vanilla/cli.py):

| Command | What it does |
|---|---|
| `vanilla ship` | Shows the preview link, asks "Put this live?", then deploys production |
| `vanilla undo` | Rolls production back to the last healthy release |
| `vanilla dash` (extend) | Three lights: Checks, Live site, Waiting for you |

Messages follow the existing level rule. At `noob`: "A test broke. I fixed it and the checks are green again. Nothing for you to do."

## 7. Who decides what

| Action | Default |
|---|---|
| Rerun a flaky job | Automatic, no agent |
| Autofix lint or formatting | Automatic, no agent |
| **Push finished lane work directly to `main`** | **Coordinator, after local checks pass** |
| Queue a fix item when checks fail | Coordinator, two attempts |
| Revert a red `main` | Automatic, deterministic |
| Merge a green Dependabot patch or minor update | Coordinator |
| Merge a Dependabot major update | Owner approves |
| Pipeline change from the allowlist | Coordinator, through a pull request |
| Pipeline triggers, permissions, secrets, deploy steps | Owner approves, always |
| A change over the size limit or touching a gated path | Owner approves |
| Force push or history rewrite on `main` | Never, blocked in GitHub |
| Preview deploy | Automatic after green CI on `main` |
| Production deploy | The person running Vanilla approves in `vanilla ship`; no second account |
| Rollback after a failed smoke check | Automatic, deterministic |
| Spend money, buy a domain, delete stored data | Never automatic (existing floor) |

## 8. Phasing

| Phase | Delivers | Done when |
|---|---|---|
| 0 | Force-push block, scoped token, lane pre-push hook, gated-path enforcement, hardened template, pinned image | A force push to `main` is rejected by GitHub, and a lane push to `main` is refused locally |
| 1 | Delivery tick, classification, dash lights, escalation issue | A red build produces a plain-English issue with no agent writes |
| 2 | Pipeline spec with check commands, renderer, drift check | Local checks and CI run the same commands from one file |
| 3 | Headless delivery duty, `delivery_push`, `delivery_revert`, fix items, freeze | Lane work reaches `main` without the owner, and a seeded cloud-only failure is reverted automatically |
| 4 | `ship`, `undo`, static target, preview, approval, smoke, rollback | A `noob` user reaches a live URL; a broken release rolls back by itself |
| 5 | Sentinel, Sentry triage, weekly delivery report, server target, `pipeline_propose` | A site outage with the computer off produces an issue |

Phases 0 to 2 grant no push authority and can ship first. The pipeline spec moved ahead of delivery duty because `delivery_push` needs its check commands.

## 9. Trade-offs and limits

- **`main` can be broken.** A commit can pass on the user's machine and fail in cloud CI, on another operating system or in a clean environment. Until the revert lands, `main` is red. Anyone who clones in that window gets broken code. The design accepts this and makes it short-lived and automatic to repair.
- **GitHub no longer enforces checks before `main`.** That rule is now in Python, running on the same machine as the agent. If the local check run is skipped by a bug, nothing upstream catches it before `main`. The production gate still does.
- **No second person checks a release.** A teenager approves going live alone. What protects them is that a release only starts from a commit that passed CI, an unhealthy release rolls back by itself, and nothing that costs money can happen automatically.
- **No human reads code before it lands.** What stands in for review is the local check run, the diff guard, and the simplify-then-review gate lanes already run. The quality of `main` is bounded by the quality of the test suite, which a novice cannot judge.
- **GitHub cannot tell the Coordinator from a lane.** Both use a token that can write code, and such a token can push to `main`. "Only the Coordinator pushes" is enforced by the lane pre-push hook and the prompt, both of which catch mistakes only.
- **Nothing lands while the computer is off.** Pushes depend on the local check run. This is slower than cloud-side merging but uses no CI minutes before `main`.
- **Typed spec instead of free YAML.** The Coordinator cannot express every pipeline. The gain is that every change is validated by code, and a novice never reviews YAML.
- **Agents still run as the owner's OS user.** They could read the owner's own `gh` credentials from disk. Closing that requires running agents in a container or a separate OS account, which is a larger project and out of scope here.

## 10. Existing rules this design changes

These need editing in the same change that implements Phase 3:

- `ARCHITECTURE.md`, invariant 5: "Weekly agents ... cannot push/merge code". Weekly agents stay read-only. The Coordinator in delivery duty is a separate, non-weekly mode that can push to `main` and merge.
- `docs/playbooks/coordinator.md`: "the single interactive session", and placing queue items "after owner agreement". Delivery duty adds headless runs and lets the Coordinator queue bounded fix items without asking.
- `coordinator.py` prompt: "wait for the owner". Applies to the interactive session only.
- Lane prompt in `lanes.py`: "Before pushing or opening your PR". Lanes push their branch and stop; the Coordinator integrates it.
- `CONTRIBUTING.md` safety list: add the delivery caps, the force-push block, and the production gate beside `MAX_CEO_RETOURS`.

The weekly CEO and Site Check stay strictly read-only.

## 11. Testing

All offline, matching the current rule:

- Inject `gh` and `git` through function parameters, as `probe_github_actions_quota` already does with `gh_fn` ([local_runners.py:1118](../../src/vanilla/local_runners.py)), and replay recorded output.
- Table-driven tests for `delivery_push`: one case per refusal reason, including every "cheat to green" pattern.
- A test that the tree tested locally is the tree pushed, including when `main` moves mid-run.
- A test that `delivery_revert` refuses to push if the reverted tree does not match a known-green commit.
- Cap and freeze tests: a fourth auto-revert cannot start, and no push happens while frozen or while `STOP-CHAIN` exists.
- Golden-file tests for rendered workflows, including that deploy jobs depend on check jobs.

## 12. Decisions

**Decided**

- The Coordinator can push and merge.
- The Coordinator can push directly to `main`, without a pull request.
- Keep it simple and safe by default, so teenagers can manage every part of it (see the design rule in section 1).
- The person running Vanilla approves going live themselves. No parent or second account is required, whatever their age.

**Still needed from the owner**

1. **Agent identity.** Fine-grained personal token (simple, manual to create) or a per-user GitHub App (smoother setup, more to build). Recommended: token first, App in Phase 5.
2. **Second deploy target.** Which host for apps with a server. Criteria: a hard spending cap, OIDC deploys from Actions, a rollback command, and preview environments.
3. **Multi-OS projects.** If a project must pass on several operating systems before landing, should it be switched to the pull-request path instead of direct push? Recommended: yes, as a per-project setting.
4. **Who pays.** Nothing spends money automatically. If a project ever needs a paid host or a domain, whose account and card that goes on is not decided.

## 13. Facts to verify before building

These depend on current GitHub and hosting-provider terms, which were not checked while writing this draft:

- Whether a rule blocking force pushes and deletion of the default branch, environment required reviewers, and GitHub Pages are available for **private** repos on the free plan. The ruleset request shape was checked against GitHub's REST documentation; plan availability and the token permission needed to create a ruleset are not stated there. `vanilla delivery setup --apply` reports a refusal plainly if the plan does not allow it. Production no longer depends on environment reviewers: it is a workflow started by `vanilla ship`, which works on any plan. Reviewers remain an optional extra where the plan offers them.
- The exact fine-grained token permissions needed to push to `main` and to push changes under `.github/workflows/`, and that a token with read-only Actions access cannot start a workflow.
- Current free-tier limits and spending-cap support for each candidate server host.
