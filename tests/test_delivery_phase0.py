"""Offline tests for the delivery ground rules (Phase 0 of docs/design/agent-managed-cicd.md)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import yaml
from typer.testing import CliRunner

import vanilla.lanes as lanes_module
from vanilla.agents.base import AgentRunRequest, AgentRunResult
from vanilla.cli import app
from vanilla.config import AgentName, LaneConfig, ProjectConfig, VanillaConfig, save_config
from vanilla.credentials import (
    AGENT_GH_TOKEN_VAR,
    agent_git_env,
    agent_github_token,
    save_agent_github_token,
)
from vanilla.delivery import (
    RULESET_NAME,
    apply_main_protection,
    inspect_main_protection,
    install_lane_push_guards,
    main_protection_payload,
    phase0_readiness,
    readiness_ok,
)
from vanilla.lanes import run_lane
from vanilla.local_runners import is_image_pinned, render_runners_compose_yaml, resolve_image_digest
from vanilla.safety import (
    LANE_ENV_VAR,
    PUSH_GUARD_MARKER,
    ensure_lane_push_guard,
    evaluate_pre_push,
    install_git_safety_hooks,
    lane_push_guard_state,
    match_gated_paths,
    render_git_safety_hook,
)
from vanilla.templates import PINNED_ACTIONS, render_github_ci_workflow

GATED = [".github/workflows/**", "infra/**", "deploy/**"]
ZERO = "0" * 40


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def _make_repo_with_remote(tmp_path: Path) -> tuple[Path, Path]:
    """A working repo on `main` with one pushed commit, and its bare `origin`."""
    remote = tmp_path / "origin.git"
    repo = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Test Dev")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "remote", "add", "origin", str(remote))
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "build-queue.md").write_text("- [ ] A1 | build | default | Do the task\n", encoding="utf-8")
    _git(repo, "add", "-A")
    assert _git(repo, "commit", "-q", "-m", "base").returncode == 0
    assert _git(repo, "push", "-q", "origin", "main").returncode == 0
    return repo, remote


def _sha(repo: Path, ref: str = "HEAD") -> str:
    return _git(repo, "rev-parse", ref).stdout.strip()


def _commit_file(repo: Path, rel: str, text: str, message: str) -> str:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    assert _git(repo, "commit", "-q", "-m", message).returncode == 0
    return _sha(repo)


def test_match_gated_paths_understands_double_star_and_windows_separators():
    changed = [
        ".github/workflows/ci.yml",
        ".github\\workflows\\deploy.yml",
        ".github/dependabot.yml",
        "infra/terraform/main.tf",
        "deployment/notes.md",
        "src/app.py",
    ]
    assert match_gated_paths(changed, GATED) == [
        ".github/workflows/ci.yml",
        ".github/workflows/deploy.yml",
        "infra/terraform/main.tf",
    ]
    assert match_gated_paths(changed, []) == []
    assert match_gated_paths(["a/b/secret.pem", "secret.pem", "a/b/c.txt"], ["**/*.pem"]) == [
        "a/b/secret.pem",
        "secret.pem",
    ]


def test_pre_push_guard_only_restricts_lanes(tmp_path: Path):
    repo, _remote = _make_repo_with_remote(tmp_path)
    base = _sha(repo)
    lane_env = {LANE_ENV_VAR: "primary"}

    # A normal feature branch from a lane is allowed.
    _git(repo, "switch", "-q", "-c", "feature")
    feature = _commit_file(repo, "app.py", "print('hi')\n", "feature work")
    feature_line = f"refs/heads/feature {feature} refs/heads/feature {ZERO}\n"
    assert evaluate_pre_push(repo, feature_line, default_branch="main", gated_patterns=GATED, env=lane_env) == []

    # A lane pushing to the default branch is refused; the owner (no lane marker) is not.
    main_line = f"refs/heads/feature {feature} refs/heads/main {base}\n"
    refused = evaluate_pre_push(repo, main_line, default_branch="main", gated_patterns=GATED, env=lane_env)
    assert len(refused) == 1 and "may not push to `main`" in refused[0]
    assert evaluate_pre_push(repo, main_line, default_branch="main", gated_patterns=GATED, env={}) == []

    # A lane deleting the default branch is refused too.
    delete_line = f"(delete) {ZERO} refs/heads/main {base}\n"
    assert evaluate_pre_push(repo, delete_line, default_branch="main", gated_patterns=GATED, env=lane_env)

    # A lane branch that changes a workflow file is refused, on a new branch and on an existing one.
    _git(repo, "switch", "-q", "-c", "sneaky", "main")
    sneaky = _commit_file(repo, ".github/workflows/ci.yml", "name: CI\n", "edit workflow")
    new_branch_line = f"refs/heads/sneaky {sneaky} refs/heads/sneaky {ZERO}\n"
    gated = evaluate_pre_push(repo, new_branch_line, default_branch="main", gated_patterns=GATED, env=lane_env)
    assert len(gated) == 1 and ".github/workflows/ci.yml" in gated[0]
    existing_line = f"refs/heads/sneaky {sneaky} refs/heads/sneaky {base}\n"
    assert evaluate_pre_push(repo, existing_line, default_branch="main", gated_patterns=GATED, env=lane_env)

    # The owner can explicitly allow a gated change for one push.
    allowed = {**lane_env, "VANILLA_ALLOW_GATED": "1"}
    assert evaluate_pre_push(repo, new_branch_line, default_branch="main", gated_patterns=GATED, env=allowed) == []


def test_lane_push_guard_install_is_idempotent_and_respects_foreign_hooks(tmp_path: Path):
    repo, _remote = _make_repo_with_remote(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-push"

    assert lane_push_guard_state(repo) == "absent"
    assert ensure_lane_push_guard(repo) == "installed"
    guard_only = hook.read_text(encoding="utf-8")
    assert PUSH_GUARD_MARKER in guard_only
    assert "safety check" not in guard_only  # auto-install must not add a scan the owner did not ask for
    assert "\r" not in guard_only
    assert ensure_lane_push_guard(repo) == "present"

    # An older Vanilla scan-only hook is upgraded and keeps its scan.
    hook.write_text(render_git_safety_hook(strict=True), encoding="utf-8")
    assert lane_push_guard_state(repo) == "outdated"
    assert ensure_lane_push_guard(repo) == "installed"
    upgraded = hook.read_text(encoding="utf-8")
    assert PUSH_GUARD_MARKER in upgraded and "safety check" in upgraded and "--strict" in upgraded

    # Someone else's hook is never overwritten.
    hook.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
    assert ensure_lane_push_guard(repo) == "foreign"
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\necho custom\n"

    assert ensure_lane_push_guard(tmp_path / "not-a-repo") == "not_git"

    # The explicit installer writes the guard into pre-push but not into pre-commit.
    hooks = install_git_safety_hooks(repo, strict=False)
    texts = {h.name: h.read_text(encoding="utf-8") for h in hooks}
    assert PUSH_GUARD_MARKER in texts["pre-push"]
    assert PUSH_GUARD_MARKER not in texts["pre-commit"]


def test_real_git_push_is_blocked_for_lanes_but_not_for_the_owner(tmp_path: Path):
    repo, _remote = _make_repo_with_remote(tmp_path)
    home = tmp_path / "vhome"
    save_config(VanillaConfig(project=ProjectConfig(name="work", path=str(repo))), home=home)
    assert ensure_lane_push_guard(repo) == "installed"
    _commit_file(repo, "app.py", "print('v2')\n", "second commit")

    base_env = {**os.environ, "VANILLA_HOME": str(home)}
    base_env.pop(LANE_ENV_VAR, None)

    blocked = _git(repo, "push", "origin", "main", env={**base_env, LANE_ENV_VAR: "primary"})
    assert blocked.returncode != 0, blocked.stdout + blocked.stderr
    assert _git(repo, "rev-parse", "origin/main").stdout.strip() != _sha(repo)

    lane_branch = _git(repo, "push", "origin", "HEAD:refs/heads/lane-work", env={**base_env, LANE_ENV_VAR: "primary"})
    assert lane_branch.returncode == 0, lane_branch.stdout + lane_branch.stderr

    owner = _git(repo, "push", "origin", "main", env=base_env)
    assert owner.returncode == 0, owner.stdout + owner.stderr


class _WorkflowEditingBackend:
    """Stands in for an agent CLI: commits a workflow change on a new branch, then reports success."""

    name = AgentName.CLAUDE
    seen_env: dict[str, str] = {}

    def find_binary(self) -> str:
        return "fake-agent"

    def build_command(self, req: AgentRunRequest) -> list[str]:
        return ["fake-agent", "-p", req.prompt]

    def run(self, req: AgentRunRequest) -> AgentRunResult:
        type(self).seen_env = dict(req.env_overrides)
        _git(req.cwd, "switch", "-q", "-c", "lane/a1")
        _commit_file(req.cwd, ".github/workflows/ci.yml", "name: CI\n", "agent edits workflow")
        _git(req.cwd, "switch", "-q", "main")
        return AgentRunResult(
            agent=self.name, command=["fake-agent"], returncode=0, stdout="done", stderr="", duration_sec=0.1
        )


def test_run_lane_stops_when_the_agent_touches_a_gated_path(tmp_path: Path, monkeypatch):
    repo, _remote = _make_repo_with_remote(tmp_path)
    home = tmp_path / "vhome"
    monkeypatch.setenv(AGENT_GH_TOKEN_VAR, "test-scoped-token")
    monkeypatch.setattr(lanes_module, "get_backend", lambda _agent: _WorkflowEditingBackend())

    cfg = VanillaConfig(
        project=ProjectConfig(name="work", path=str(repo)),
        lanes=[LaneConfig(name="primary", folder=str(repo), queue_file="docs/build-queue.md")],
    )
    cfg.resource_guard.enabled = False
    cfg.tools.librarian_mode = "disabled"

    logs: list[str] = []
    rc = run_lane(cfg, "primary", home=home, log_fn=logs.append)

    assert rc == 2
    assert any("GATED-PATH STOP" in ln and ".github/workflows/ci.yml" in ln for ln in logs)
    # The lane marked the agent process and handed it the scoped identity, not the owner's login.
    assert _WorkflowEditingBackend.seen_env[LANE_ENV_VAR] == "primary"
    assert _WorkflowEditingBackend.seen_env["GH_TOKEN"] == "test-scoped-token"
    # The push guard was installed in the lane folder before the agent ran.
    assert lane_push_guard_state(repo) == "present"


def test_agent_git_env_is_empty_without_a_token_and_scoped_with_one(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    monkeypatch.delenv(AGENT_GH_TOKEN_VAR, raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    assert agent_github_token(home=home) == ""
    assert agent_git_env(home) == {}

    env_file = save_agent_github_token("  test-scoped-token  ", home=home)
    assert env_file == home / ".env"
    assert agent_github_token(home=home) == "test-scoped-token"

    monkeypatch.setattr("vanilla.credentials.shutil.which", lambda _name: "/usr/bin/gh")
    env = agent_git_env(home)
    assert env["GH_TOKEN"] == env["GITHUB_TOKEN"] == "test-scoped-token"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == env["GIT_CONFIG_KEY_1"] == "credential.https://github.com.helper"
    assert env["GIT_CONFIG_VALUE_0"] == ""  # clears the owner's inherited helper first
    assert env["GIT_CONFIG_VALUE_1"] == "!gh auth git-credential"

    # Existing per-process git config is extended, never overwritten.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    shifted = agent_git_env(home)
    assert shifted["GIT_CONFIG_COUNT"] == "5"
    assert "GIT_CONFIG_KEY_3" in shifted and "GIT_CONFIG_KEY_0" not in shifted

    # Without `gh`, only the token variables are set.
    monkeypatch.setattr("vanilla.credentials.shutil.which", lambda _name: None)
    assert "GIT_CONFIG_COUNT" not in agent_git_env(home)


def test_generated_ci_workflow_is_least_privilege_time_boxed_and_pinned():
    text = render_github_ci_workflow(["python", "typescript"], default_branch="main")
    doc = yaml.safe_load(text)

    assert doc["permissions"] == {"contents": "read"}
    assert set(doc["jobs"]) == {"python-checks", "node-checks"}
    for job in doc["jobs"].values():
        assert job["timeout-minutes"] == 15
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]

    # Every pin is a full commit hash with a readable version comment for Dependabot.
    for name, (sha, version) in PINNED_ACTIONS.items():
        assert re.fullmatch(r"[0-9a-f]{40}", sha)
        assert f"{name}@{sha} # {version}" in text
    assert "pull_request_target" not in text

    # The cloud-first / local-fallback variant keeps the same hardening.
    dual = yaml.safe_load(
        render_github_ci_workflow(
            ["python"], "main", self_hosted_labels=["self-hosted", "vanilla-local"], cloud_first_local_fallback=True
        )
    )
    assert dual["permissions"] == {"contents": "read"}
    assert dual["jobs"]["python-checks"]["timeout-minutes"] == 15


def test_runner_image_pinning_and_compose_warning():
    assert is_image_pinned("myoung34/github-runner@sha256:" + "a" * 64)
    assert not is_image_pinned("myoung34/github-runner:latest")

    cfg = VanillaConfig(project=ProjectConfig(name="demo", path="/tmp/demo"))
    assert "WARNING" in render_runners_compose_yaml(cfg)

    calls: list[list[str]] = []
    digest = "myoung34/github-runner@sha256:" + "b" * 64

    def fake_docker(cmd: list[str]) -> tuple[int, str]:
        calls.append(cmd)
        if cmd[:2] == ["docker", "pull"]:
            return 0, "pulled"
        return 0, f"other/mirror@sha256:{'c' * 64}\n{digest}\n"

    assert resolve_image_digest("myoung34/github-runner:latest", pull=True, runner_fn=fake_docker) == digest
    assert calls[0][:2] == ["docker", "pull"]
    assert resolve_image_digest(digest, runner_fn=fake_docker) == digest
    assert resolve_image_digest("x/y:latest", runner_fn=lambda _cmd: (1, "No such image")) is None

    cfg.local_runners.docker_image = digest
    pinned_compose = render_runners_compose_yaml(cfg)
    assert "WARNING" not in pinned_compose
    services = yaml.safe_load(pinned_compose)["services"]
    assert all(svc["image"] == digest for svc in services.values())


def test_main_protection_inspect_and_apply(tmp_path: Path, monkeypatch):
    home = tmp_path / "vhome"
    cfg = VanillaConfig(
        project=ProjectConfig(name="demo", path=str(tmp_path), remote="https://github.com/example-owner/demo.git")
    )

    payload = main_protection_payload()
    assert payload["name"] == RULESET_NAME
    assert payload["enforcement"] == "active" and payload["target"] == "branch"
    assert payload["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    assert [r["type"] for r in payload["rules"]] == ["deletion", "non_fast_forward"]
    assert "bypass_actors" not in payload  # nobody may bypass, including the owner

    state = {"rules": [{"type": "deletion"}], "posts": []}

    def fake_gh(args: list[str]) -> tuple[int, str]:
        if "--method" in args:
            body = json.loads(Path(args[args.index("--input") + 1]).read_text(encoding="utf-8"))
            state["posts"].append((args[3], body))
            state["rules"] = [{"type": r["type"]} for r in body["rules"]]
            return 0, "{}"
        assert args == ["api", "repos/example-owner/demo/rules/branches/main"]
        return 0, json.dumps(state["rules"])

    before = inspect_main_protection(cfg, gh_fn=fake_gh)
    assert before.state == "unprotected" and before.missing_rules == ["non_fast_forward"]
    assert "force-pushed" in before.detail

    applied = apply_main_protection(cfg, home=home, gh_fn=fake_gh)
    assert applied["ok"] is True and applied["changed"] is True
    assert state["posts"] == [("repos/example-owner/demo/rulesets", payload)]
    assert inspect_main_protection(cfg, gh_fn=fake_gh).state == "protected"

    # Idempotent: a second run posts nothing.
    again = apply_main_protection(cfg, home=home, gh_fn=fake_gh)
    assert again == {"ok": True, "changed": False, "detail": again["detail"]}
    assert len(state["posts"]) == 1

    # A refusal from GitHub is reported plainly, not raised.
    refused = apply_main_protection(
        cfg,
        home=home,
        gh_fn=lambda args: (1, "HTTP 403: Upgrade to GitHub Pro") if "--method" in args else (0, "[]"),
    )
    assert refused["ok"] is False and "403" in refused["detail"]

    # Offline, or with no GitHub remote, the answer is "unknown" and never "protected".
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    assert inspect_main_protection(cfg).state == "unknown"
    no_remote = VanillaConfig(project=ProjectConfig(name="demo", path=str(tmp_path)))
    assert inspect_main_protection(no_remote, gh_fn=fake_gh).state == "unknown"


def test_readiness_checklist_and_delivery_cli(tmp_path: Path, monkeypatch):
    repo, _remote = _make_repo_with_remote(tmp_path)
    home = tmp_path / "vhome"
    monkeypatch.setenv("VANILLA_HOME", str(home))
    monkeypatch.setenv("VANILLA_SKIP_GH", "1")
    monkeypatch.delenv(AGENT_GH_TOKEN_VAR, raising=False)

    cfg = VanillaConfig(
        project=ProjectConfig(name="work", path=str(repo), remote="https://github.com/example-owner/work.git"),
        lanes=[LaneConfig(name="primary", folder=str(repo), queue_file="docs/build-queue.md")],
    )
    save_config(cfg, home=home)

    items = {i.name: i for i in phase0_readiness(cfg, home=home)}
    assert items["Main branch cannot be rewritten"].status == "unknown"
    assert items["Agents use their own limited GitHub key"].status == "todo"
    assert items["Lanes are kept off the main branch"].status == "todo"
    assert items["Local CI runner image is locked"].status == "n/a"
    assert readiness_ok(list(items.values())) is False  # "unknown" never counts as ready

    runner = CliRunner()
    dry = runner.invoke(app, ["delivery", "setup"])
    assert dry.exit_code == 0 and "Dry run" in dry.output
    assert lane_push_guard_state(repo) == "absent"  # a dry run changes nothing

    assert install_lane_push_guards(cfg) == {"primary": "installed"}
    saved = runner.invoke(app, ["delivery", "token"], input="test-scoped-token\n")
    assert saved.exit_code == 0, saved.output
    assert "test-scoped-token" not in saved.output  # typed hidden, never echoed
    assert agent_github_token(home=home) == "test-scoped-token"

    protected_gh = lambda _args: (0, json.dumps([{"type": "deletion"}, {"type": "non_fast_forward"}]))  # noqa: E731
    assert readiness_ok(phase0_readiness(cfg, home=home, gh_fn=protected_gh)) is True

    status = runner.invoke(app, ["delivery", "status"])
    assert status.exit_code == 0 and "Delivery Ground Rules" in status.output
