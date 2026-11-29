"""Delivery ground rules: the checks that must hold before any agent gets push authority.

Phase 0 of `docs/design/agent-managed-cicd.md`:
  - The default branch can never be force-pushed or deleted (a GitHub ruleset, no bypass).
  - Agents run with a scoped GitHub token instead of the owner's login.
  - Lane folders carry a pre-push guard that keeps lanes off the default branch and gated paths.
  - Local CI runner images are pinned to an exact digest.

Everything here is deterministic Python. No agent is involved.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vanilla.config import VanillaConfig, vanilla_home
from vanilla.credentials import agent_github_token
from vanilla.local_runners import _extract_repo_owner_name, is_image_pinned
from vanilla.safety import ensure_lane_push_guard, lane_push_guard_state

RULESET_NAME = "vanilla-protect-default-branch"
# GitHub ruleset rule types: "deletion" blocks deleting the branch, "non_fast_forward" blocks force pushes.
REQUIRED_RULE_TYPES: tuple[str, ...] = ("deletion", "non_fast_forward")

GhFn = Callable[[list[str]], tuple[int, str]]


@dataclass
class MainProtectionStatus:
    state: str  # "protected" | "unprotected" | "unknown"
    missing_rules: list[str]
    detail: str


@dataclass
class ReadinessItem:
    name: str
    status: str  # "ok" | "todo" | "unknown" | "n/a"
    detail: str
    fix: str = ""


def main_protection_payload() -> dict[str, Any]:
    """Ruleset that blocks force pushes to and deletion of the default branch, for everyone.

    There is deliberately no `bypass_actors` entry: the point is that even a mistaken push by the
    owner or an agent stays recoverable with a revert.
    """
    return {
        "name": RULESET_NAME,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [{"type": rule_type} for rule_type in REQUIRED_RULE_TYPES],
    }


def _gh_runner(gh_fn: GhFn | None) -> GhFn | None:
    """Return a callable that runs `gh`, or None when GitHub must not or cannot be contacted."""
    if gh_fn is not None:
        return gh_fn
    if os.environ.get("VANILLA_SKIP_GH") == "1" or not shutil.which("gh"):
        return None

    def _run(args: list[str]) -> tuple[int, str]:
        try:
            proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=20)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    return _run


def inspect_main_protection(cfg: VanillaConfig, *, gh_fn: GhFn | None = None) -> MainProtectionStatus:
    """Ask GitHub which rules are active on the default branch. Read-only."""
    owner, repo = _extract_repo_owner_name(cfg.project.remote if cfg.project else "")
    if not owner or not repo:
        return MainProtectionStatus("unknown", list(REQUIRED_RULE_TYPES), "No GitHub remote is configured for this project.")
    run = _gh_runner(gh_fn)
    if run is None:
        return MainProtectionStatus("unknown", list(REQUIRED_RULE_TYPES), "GitHub was not contacted (`gh` unavailable or skipped).")

    branch = cfg.project.default_branch if cfg.project else "main"
    rc, out = run(["api", f"repos/{owner}/{repo}/rules/branches/{branch}"])
    if rc != 0:
        return MainProtectionStatus("unknown", list(REQUIRED_RULE_TYPES), f"Could not read branch rules: {out[:200]}")
    try:
        active = {str(rule.get("type")) for rule in json.loads(out or "[]") if isinstance(rule, dict)}
    except ValueError:
        return MainProtectionStatus("unknown", list(REQUIRED_RULE_TYPES), "GitHub returned an unreadable answer.")

    missing = [rule_type for rule_type in REQUIRED_RULE_TYPES if rule_type not in active]
    if missing:
        return MainProtectionStatus(
            "unprotected",
            missing,
            f"`{branch}` can still be {' and '.join(_plain_rule(m) for m in missing)}.",
        )
    return MainProtectionStatus("protected", [], f"`{branch}` cannot be force-pushed or deleted.")


def _plain_rule(rule_type: str) -> str:
    return {"deletion": "deleted", "non_fast_forward": "force-pushed"}.get(rule_type, rule_type)


def apply_main_protection(
    cfg: VanillaConfig,
    *,
    home: Path | None = None,
    gh_fn: GhFn | None = None,
) -> dict[str, Any]:
    """Create the default-branch ruleset on GitHub. Idempotent: does nothing when already protected.

    Runs with the owner's own `gh` login, because creating a ruleset needs admin rights that the
    agents' scoped token must not have.
    """
    status = inspect_main_protection(cfg, gh_fn=gh_fn)
    if status.state == "protected":
        return {"ok": True, "changed": False, "detail": status.detail}

    owner, repo = _extract_repo_owner_name(cfg.project.remote if cfg.project else "")
    run = _gh_runner(gh_fn)
    if not owner or not repo or run is None:
        return {"ok": False, "changed": False, "detail": status.detail}

    payload_path = (home or vanilla_home()) / "generated" / "delivery" / "main-protection-ruleset.json"
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(json.dumps(main_protection_payload(), indent=2) + "\n", encoding="utf-8")

    rc, out = run(["api", "--method", "POST", f"repos/{owner}/{repo}/rulesets", "--input", str(payload_path)])
    if rc != 0:
        return {
            "ok": False,
            "changed": False,
            "detail": (
                f"GitHub refused the rule: {out[:300]} "
                "(Rulesets may not be available for this repository's plan or visibility, or your login lacks admin rights.)"
            ),
            "payload_path": str(payload_path),
        }
    after = inspect_main_protection(cfg, gh_fn=gh_fn)
    return {
        "ok": after.state == "protected",
        "changed": True,
        "detail": after.detail,
        "payload_path": str(payload_path),
    }


def install_lane_push_guards(cfg: VanillaConfig) -> dict[str, str]:
    """Install the lane push guard in every lane folder. Returns lane name -> outcome."""
    return {
        lane.name: (
            ensure_lane_push_guard(Path(lane.folder).expanduser())
            if Path(lane.folder).expanduser().is_dir()
            else "missing_folder"
        )
        for lane in cfg.lanes
    }


def phase0_readiness(
    cfg: VanillaConfig,
    *,
    home: Path | None = None,
    gh_fn: GhFn | None = None,
) -> list[ReadinessItem]:
    """Plain-language checklist of the ground rules. Read-only."""
    items: list[ReadinessItem] = []

    prot = inspect_main_protection(cfg, gh_fn=gh_fn)
    items.append(
        ReadinessItem(
            name="Main branch cannot be rewritten",
            status={"protected": "ok", "unprotected": "todo"}.get(prot.state, "unknown"),
            detail=prot.detail,
            fix="" if prot.state == "protected" else "vanilla delivery setup --apply",
        )
    )

    has_token = bool(agent_github_token(home=home))
    items.append(
        ReadinessItem(
            name="Agents use their own limited GitHub key",
            status="ok" if has_token else "todo",
            detail="A scoped token is stored for agent runs."
            if has_token
            else "Agents still act with your full GitHub login.",
            fix="" if has_token else "vanilla delivery token",
        )
    )

    gated = list(cfg.project.owner_gated_paths) if cfg.project else []
    items.append(
        ReadinessItem(
            name="Owner-only files are listed",
            status="ok" if gated else "todo",
            detail=", ".join(gated) if gated else "No owner-gated paths are configured.",
            fix="" if gated else "Add `owner_gated_paths` under `project:` in config.yaml",
        )
    )

    if cfg.lanes:
        states = {
            lane.name: (
                lane_push_guard_state(Path(lane.folder).expanduser())
                if Path(lane.folder).expanduser().is_dir()
                else "missing_folder"
            )
            for lane in cfg.lanes
        }
        unguarded = sorted(name for name, st in states.items() if st != "present")
        items.append(
            ReadinessItem(
                name="Lanes are kept off the main branch",
                status="ok" if not unguarded else "todo",
                detail="Every lane folder has the push guard."
                if not unguarded
                else "No push guard yet in: " + ", ".join(f"{n} ({states[n]})" for n in unguarded),
                fix="" if not unguarded else "vanilla delivery setup --apply",
            )
        )
    else:
        items.append(
            ReadinessItem(
                name="Lanes are kept off the main branch",
                status="n/a",
                detail="No build lanes are configured yet.",
            )
        )

    if cfg.local_runners.enabled:
        pinned = is_image_pinned(cfg.local_runners.docker_image)
        items.append(
            ReadinessItem(
                name="Local CI runner image is locked",
                status="ok" if pinned else "todo",
                detail=cfg.local_runners.docker_image,
                fix="" if pinned else "vanilla runners pin --pull",
            )
        )
        boxed_in = not cfg.local_runners.allow_docker_in_jobs
        items.append(
            ReadinessItem(
                name="Local CI jobs are boxed in",
                status="ok" if boxed_in else "todo",
                detail="CI jobs cannot reach Docker on this computer."
                if boxed_in
                else "CI jobs can control Docker on this computer (`allow_docker_in_jobs` is on).",
                fix="" if boxed_in else "Set `local_runners.allow_docker_in_jobs: false` in config.yaml",
            )
        )
    else:
        items.append(
            ReadinessItem(
                name="Local CI runner image is locked",
                status="n/a",
                detail="Local Docker runners are not enabled.",
            )
        )
    return items


def readiness_ok(items: list[ReadinessItem]) -> bool:
    """True when nothing is left to do. Unknown counts as not ready: push authority needs proof."""
    return all(item.status in ("ok", "n/a") for item in items)
