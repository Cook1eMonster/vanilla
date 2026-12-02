"""Typed configuration schema and project-type behavior presets for Vanilla.

All runtime paths respect `$VANILLA_HOME` (default: `~/.vanilla`), keeping tests and
multiple installations completely isolated.
"""

from __future__ import annotations

import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

DEFAULT_CORE_INSTRUCTION = (
    "Be very concise, be brutally honest, if you don't know an answer just say so."
)

DEFAULT_ENGINEERING_PRINCIPLES: list[str] = [
    "Pragmatic DDD: Name modules after real domain concepts, keep routes/UI thin, keep one shared source of truth per business rule, and avoid pass-through layers.",
    "Moderate FP: Write small pure functions for rules, calculations, and transformations (same input -> same output, no hidden state) so tests stay fast and certain — no type/monad ceremony.",
    "One item, one fresh session: Carve assembly-lane jobs to land between 20% and 40% of the active model's verified context window.",
]


class AgentName(StrEnum):
    CLAUDE = "claude"
    GEMINI = "gemini"


class ExperienceLevel(StrEnum):
    NOOB = "noob"
    NORMAL = "normal"
    PRO = "pro"


class ProjectType(StrEnum):
    GREENFIELD = "greenfield"
    BROWNFIELD = "brownfield"
    GROWTH = "growth"
    MATURE = "mature"
    MAINTENANCE = "maintenance"


class BehaviorPreset(BaseModel):
    """How Vanilla adjusts agent behavior, search posture, and guardrails for a project type."""

    project_type: ProjectType
    summary: str
    use_librarian_zoom_in: bool
    librarian_max_hits: int
    librarian_max_per_file: int
    librarian_excerpt_lines: int
    require_callers_before_edit: bool
    require_history_before_delete: bool
    canonical_specs_first: bool
    context_target: tuple[float, float] = (0.20, 0.40)
    context_flag: float = 0.45
    recommended_rules: list[str] = Field(default_factory=list)


PROJECT_BEHAVIOR_PRESETS: dict[ProjectType, BehaviorPreset] = {
    ProjectType.GREENFIELD: BehaviorPreset(
        project_type=ProjectType.GREENFIELD,
        summary="Small or brand-new codebase. Fast iteration; read files directly instead of heavy search indirection.",
        use_librarian_zoom_in=False,
        librarian_max_hits=8,
        librarian_max_per_file=3,
        librarian_excerpt_lines=45,
        require_callers_before_edit=False,
        require_history_before_delete=False,
        canonical_specs_first=False,
        context_target=(0.20, 0.40),
        context_flag=0.45,
        recommended_rules=[
            "Read files directly when the codebase is small; skip search indirection until the repo grows.",
            "Keep modules small and cohesive from day one; write tests alongside each feature.",
            "Keep one item per fresh session so context stays in the 20-40% sweet spot.",
        ],
    ),
    ProjectType.BROWNFIELD: BehaviorPreset(
        project_type=ProjectType.BROWNFIELD,
        summary="Existing codebase with history and hidden coupling. Always map callers and history before changing behavior.",
        use_librarian_zoom_in=True,
        librarian_max_hits=8,
        librarian_max_per_file=2,
        librarian_excerpt_lines=30,
        require_callers_before_edit=True,
        require_history_before_delete=True,
        canonical_specs_first=True,
        context_target=(0.20, 0.40),
        context_flag=0.45,
        recommended_rules=[
            "Always locate with Librarian first, then check `related_files`, `find_callers`, and `search_history` before editing.",
            "Never remove an apparent safeguard without checking git history for why it exists.",
            "Add characterization tests before refactoring existing behavior.",
        ],
    ),
    ProjectType.GROWTH: BehaviorPreset(
        project_type=ProjectType.GROWTH,
        summary="Active, rapidly changing codebase. Balance speed with denoising search and collision checks across lanes.",
        use_librarian_zoom_in=True,
        librarian_max_hits=8,
        librarian_max_per_file=2,
        librarian_excerpt_lines=30,
        require_callers_before_edit=True,
        require_history_before_delete=False,
        canonical_specs_first=False,
        context_target=(0.20, 0.40),
        context_flag=0.45,
        recommended_rules=[
            "Follow the 3-step Zoom-In: Locate via Librarian -> Check hidden links -> Read full sections before editing.",
            "Check for file collisions before scheduling parallel lanes.",
            "Match model strength to task risk: lightest model that passes cleanly on the first try.",
        ],
    ),
    ProjectType.MATURE: BehaviorPreset(
        project_type=ProjectType.MATURE,
        summary="Production system where regressions are expensive. Tight search excerpts, strict caller checks, and conservative merges.",
        use_librarian_zoom_in=True,
        librarian_max_hits=6,
        librarian_max_per_file=2,
        librarian_excerpt_lines=24,
        require_callers_before_edit=True,
        require_history_before_delete=True,
        canonical_specs_first=True,
        context_target=(0.20, 0.35),
        context_flag=0.40,
        recommended_rules=[
            "Always run `find_callers` before changing any signature or return value.",
            "Always run `search_history` before removing or relaxing any check or safeguard.",
            "Never lighten model strength on sensitive or owner-gated paths.",
        ],
    ),
    ProjectType.MAINTENANCE: BehaviorPreset(
        project_type=ProjectType.MAINTENANCE,
        summary="Stability-focused bugfix & dependency upkeep mode. Minimal diffs, zero unrequested refactors.",
        use_librarian_zoom_in=True,
        librarian_max_hits=6,
        librarian_max_per_file=2,
        librarian_excerpt_lines=24,
        require_callers_before_edit=True,
        require_history_before_delete=True,
        canonical_specs_first=True,
        context_target=(0.20, 0.35),
        context_flag=0.40,
        recommended_rules=[
            "Keep diffs minimal and surgical; do not refactor unrelated code.",
            "Reproduce every bug with a failing test before writing a fix.",
            "Require owner approval before any release tag or schema/infra change.",
        ],
    ),
}


def preset_for(project_type: ProjectType | str) -> BehaviorPreset:
    pt = ProjectType(project_type) if isinstance(project_type, str) else project_type
    return PROJECT_BEHAVIOR_PRESETS[pt]


class GpuInfo(BaseModel):
    name: str
    vendor: str = "unknown"
    vram_mb: int | None = None
    driver: str | None = None
    power_limit_w: float | None = None


class LibrarianProfile(StrEnum):
    """Benchmark-selected Librarian stack maximizing token efficiency & output quality without degrading host performance."""

    HYBRID_GPU_FULL = "hybrid-gpu-full"      # CUDA/MPS: FTS5 + semantic chunking + dense vectors + reranking
    HYBRID_CPU_LIGHT = "hybrid-cpu-light"    # Fast CPU: FTS5 + AST semantic chunking + lightweight quantized ONNX vectors
    FTS5_SYMBOL_EXACT = "fts5-symbol-exact"  # Lean/tight HW: zero-GPU SQLite FTS5 + exact symbol outlines + git co-change


class LibrarianBenchmarkResult(BaseModel):
    measured_at: str = ""
    fts5_index_ms: float = 0.0
    fts5_query_ms: float = 0.0
    vector_backend: str = "python-cpu"  # torch-cuda | torch-mps | numpy-cpu | python-cpu
    vector_rank_ms: float = 0.0         # estimated ms to score 2,000 x 384-dim vectors
    vectors_per_sec: int = 0
    disk_io_mb_s: float = 0.0
    recommended_profile: LibrarianProfile = LibrarianProfile.FTS5_SYMBOL_EXACT
    semantic_chunking_feasible: bool = False
    dense_vectors_feasible: bool = False
    gpu_accelerated: bool = False
    rationale: str = ""


class HardwareProfile(BaseModel):
    cpu_model: str = "unknown"
    cpu_physical_cores: int = 1
    cpu_logical_cores: int = 1
    ram_total_gb: float = 0.0
    ram_available_gb: float = 0.0
    disk_total_gb: float = 0.0
    disk_free_gb: float = 0.0
    gpus: list[GpuInfo] = Field(default_factory=list)
    recommended_max_lanes: int = 1
    recommended_test_workers: int = 2
    recommended_librarian_device: Literal["cuda", "mps", "cpu"] = "cpu"
    recommended_librarian_profile: LibrarianProfile = LibrarianProfile.FTS5_SYMBOL_EXACT
    benchmark: LibrarianBenchmarkResult | None = None


class ToolAvailability(BaseModel):
    installed: bool = False
    path: str | None = None
    version: str | None = None


class EnvironmentProfile(BaseModel):
    os_name: str = ""
    os_release: str = ""
    is_wsl: bool = False
    hostname: str = ""
    shell: str = ""
    python_version: str = ""
    tools: dict[str, ToolAvailability] = Field(default_factory=dict)


class LaneConfig(BaseModel):
    name: str
    folder: str
    queue_file: str = "docs/build-queue.md"
    weight: Literal["primary", "secondary", "accessory", "custom"] = "custom"
    description: str = ""
    agent: AgentName | None = None  # None -> inherits primary agent
    fallback_agent: AgentName | None = None  # Optional override when primary hits usage limit
    default_model: str = ""
    default_effort: str = ""
    max_retries: int = 3
    retry_wait_sec: int = 60
    limit_wait_sec: int = 1200
    test_workers: int | None = None
    enabled: bool = True


class ProjectConfig(BaseModel):
    name: str
    path: str
    remote: str = ""
    default_branch: str = "main"
    release_branch: str = "main"
    project_type: ProjectType = ProjectType.GREENFIELD
    stack: list[str] = Field(default_factory=list)
    objectives: list[str] = Field(default_factory=list)
    owner_gated_paths: list[str] = Field(
        default_factory=lambda: [".github/workflows/**", "infra/**", "deploy/**"]
    )
    coordinator_folder: str = ""
    coordinator_state_branch: str = "coordinator-state"
    lanes: list[LaneConfig] = Field(default_factory=list)


def slugify_project_name(name: str) -> str:
    """Filesystem-safe slug for per-project Librarian SQLite & Studio isolation."""
    return re.sub(r"[^a-z0-9._-]+", "-", (name or "project").strip().lower()).strip("-") or "project"


def _canonical_repo_path(raw: str) -> str:
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except OSError:
        resolved = str(Path(raw).expanduser())
    return os.path.normcase(resolved.rstrip("/\\"))


def _canonical_remote(raw: str) -> str:
    """Normalize git remote URLs (HTTPS, SSH, or owner/repo) so duplicates always match."""
    cleaned = raw.strip().lower().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    ssh = re.match(r"^[^@]+@([^:]+):(.+)$", cleaned)
    if ssh:
        return f"{ssh.group(1)}/{ssh.group(2).lstrip('/')}"
    https = re.match(r"^https?://(?:[^@]+@)?(.+)$", cleaned)
    if https:
        return https.group(1)
    if "/" in cleaned and "." not in cleaned.split("/", 1)[0]:
        return f"github.com/{cleaned}"
    return cleaned


class WeeklyRoutineConfig(BaseModel):
    enabled: bool = True
    day_of_week: Literal[
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
    ] = "friday"
    hour: int = Field(default=7, ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    # Pre-flight: deterministic hardware & software change report (no AI), before the five steps.
    system_check_enabled: bool = True
    head_librarian_enabled: bool = True
    head_librarian_agent: AgentName | None = None
    research_enabled: bool = True
    research_check_vulnerabilities: bool = True
    research_check_tech_stack: bool = True
    research_check_context_windows: bool = True
    research_extra_topics: list[str] = Field(default_factory=list)
    accountant_enabled: bool = True
    ceo_enabled: bool = True
    ceo_max_retours: int = Field(default=2, ge=0, le=2)
    site_check_enabled: bool = True
    site_check_agent: AgentName | None = None
    gate_tolerance: float = 0.01
    config_tuning_allowed: bool = True


class ShelfConfig(BaseModel):
    """An isolated, read-only reference folder stored by the Librarian (e.g. 212-page web-guidance)."""

    folder: str = ""
    description: str = ""
    auto_detect_paths: list[str] = Field(default_factory=list)


def default_shelves() -> dict[str, ShelfConfig]:
    return {
        "web-guidance": ShelfConfig(
            folder="",
            description="212-page Modern Web Guidance reference (stored in Librarian, queried on demand via shelf='web-guidance')",
            auto_detect_paths=[
                "~/.claude/plugins/marketplaces/googlechrome/skills/modern-web-guidance",
                "~/.gemini/config/plugins/modern-web-guidance-plugin/skills/modern-web-guidance",
                "~/.vanilla/shelves/modern-web-guidance",
            ],
        )
    }


class ToolsConfig(BaseModel):
    clock_enabled: bool = True
    calculator_enabled: bool = True
    librarian_mode: Literal["builtin", "external", "disabled"] = "builtin"
    external_librarian_url: str = "http://127.0.0.1:8765/mcp"
    # Name of this project's collection on the Librarian server. Empty = identify it by folder
    # (this computer) or git remote (another computer). Set by the managed Librarian.
    external_librarian_repo: str = ""
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8766
    core_instruction: str = DEFAULT_CORE_INSTRUCTION
    enforce_openspec: bool = True
    modern_web_guidance_enabled: bool = True
    shelves: dict[str, ShelfConfig] = Field(default_factory=default_shelves)
    enforce_pr_simplify_and_review: bool = True
    enforce_moderate_fp_ddd: bool = True
    engineering_principles: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ENGINEERING_PRINCIPLES)
    )
    extra_rules: list[str] = Field(default_factory=list)

    @property
    def keeps_builtin_index(self) -> bool:
        """The built-in keyword index is maintained in `external` mode too: it is the fallback
        whenever the GPU Librarian is not running or does not serve the project."""
        return self.librarian_mode in ("builtin", "external")

    def resolve_shelf_path(self, name: str) -> Path | None:
        shelf = self.shelves.get(name)
        if not shelf:
            return None
        candidates = ([shelf.folder] if shelf.folder else []) + list(shelf.auto_detect_paths)
        for raw in candidates:
            p = Path(raw).expanduser()
            if p.is_dir():
                return p.resolve()
        return None


class MetricsConfig(BaseModel):
    enabled: bool = True
    context_window_tokens: int = 1_000_000
    context_target_low: float = 0.20
    context_target_high: float = 0.40
    context_flag: float = 0.45
    model_context_windows: dict[str, int] = Field(
        default_factory=lambda: {
            "claude": 1_000_000,
            "gemini": 1_000_000,
        }
    )
    model_context_checked_at: str = ""
    disk_warn_free_gb: float = 50.0
    min_free_ram_gb: float = 4.0
    claude_sessions_dir: str = "~/.claude/projects"
    gemini_sessions_dir: str = "~/.gemini/tmp"

    def context_budget_tokens(self, model_key: str | None = None) -> tuple[int, int, int]:
        """Return (window_tokens, target_low_tokens, target_high_tokens) for a model."""
        window = (
            self.model_context_windows.get(model_key, self.context_window_tokens)
            if model_key
            else self.context_window_tokens
        )
        return (
            window,
            int(round(window * self.context_target_low)),
            int(round(window * self.context_target_high)),
        )


class SubscriptionEntry(BaseModel):
    name: str
    provider: str = "other"  # claude | gemini | github | cloud | other
    monthly_cost: float = Field(default=0.0, ge=0.0)
    weekly_allowance_note: str = ""
    active: bool = True


class AccountantConfig(BaseModel):
    enabled: bool = True
    currency: str = "USD"
    monthly_budget: float = Field(default=100.0, ge=0.0)
    warn_at_pct: float = Field(default=0.80, ge=0.1, le=1.0)
    subscriptions: list[SubscriptionEntry] = Field(default_factory=list)
    github_included_actions_minutes: int = Field(default=2000, ge=0)
    github_overage_rate_per_min: float = Field(default=0.008, ge=0.0)
    self_hosted_runners: bool = False
    api_input_rate_per_1m: dict[str, float] = Field(default_factory=dict)
    api_output_rate_per_1m: dict[str, float] = Field(default_factory=dict)

    def fixed_monthly_total(self) -> float:
        return round(sum(s.monthly_cost for s in self.subscriptions if s.active), 2)


class ResearcherConfig(BaseModel):
    enabled: bool = True
    default_engine: Literal["google"] = "google"
    max_rounds: int = Field(default=3, ge=1, le=5)
    max_results: int = Field(default=8, ge=3, le=20)
    profession: str = "software"  # Helps prioritize authoritative public portals
    custom_portals: list[str] = Field(default_factory=list)


class ResourceGuardConfig(BaseModel):
    """Auto-throttle & gaming/foreground protection so Vanilla never lags the user's PC."""

    enabled: bool = True
    auto_throttle: bool = True
    pause_on_game_detected: bool = True
    cpu_throttle_pct: float = Field(default=75.0, ge=20.0, le=99.0)
    cpu_pause_pct: float = Field(default=90.0, ge=30.0, le=100.0)
    gpu_util_pause_pct: float = Field(default=45.0, ge=10.0, le=100.0)
    gpu_vram_pause_pct: float = Field(default=50.0, ge=15.0, le=100.0)
    gpu_temp_warn_c: int = Field(default=83, ge=60, le=105)
    min_free_ram_gb: float = Field(default=4.0, ge=0.5, le=64.0)
    cooldown_poll_sec: int = Field(default=30, ge=5, le=300)
    brake_sustained_sec: int = Field(default=30, ge=0, le=300)  # Sustained CPU/GPU load required before braking
    recovery_stable_sec: int = Field(default=90, ge=0, le=900)  # Hold steady before pushing gas pedal back to full speed
    agentic_autothrottle: bool = True
    agentic_cooldown_min: int = Field(default=60, ge=5, le=1440)
    watched_foreground_apps: list[str] = Field(
        default_factory=lambda: [
            "cyberpunk2077",
            "eldenring",
            "bg3",
            "cs2",
            "dota2",
            "valorant",
            "fortnite",
            "overwatch",
            "league of legends",
            "helldivers2",
            "gta5",
            "starfield",
            "wow",
            "diablo",
            "r5apex",
            "cod",
            "minecraft",
            "blender",
            "resolve",
            "obs64",
            "unrealengine",
        ]
    )


class LocalRunnersConfig(BaseModel):
    """Hardware-sized local Docker GitHub Actions runners wired to Resource Monitor auto-throttle."""

    enabled: bool = False
    routing_mode: Literal["cloud_first_local_fallback", "local_always", "cloud_only"] = (
        "cloud_first_local_fallback"
    )
    billing_reset_day: int | None = Field(default=None, ge=1, le=31)
    fallback_threshold_pct: float = Field(default=0.95, ge=0.5, le=1.0)
    allow_paid_github_overage: bool = False  # True if user bought paid minutes and wants cloud to keep running
    runner_count: int = Field(default=1, ge=0, le=6)
    cpus_per_runner: float = Field(default=2.0, ge=0.5, le=16.0)
    memory_gb_per_runner: float = Field(default=4.0, ge=1.0, le=32.0)
    docker_image: str = "myoung34/github-runner:latest"
    container_prefix: str = "vanilla-gha-runner"
    labels: list[str] = Field(default_factory=lambda: ["self-hosted", "vanilla-local"])
    ephemeral: bool = True
    # Off by default: mounting the host Docker socket lets any CI job (including a bad dependency's
    # install script) control Docker on this computer. Turn on only if CI must build images or use `services:`.
    allow_docker_in_jobs: bool = False
    throttle_feedback_enabled: bool = True
    disable_on_standstill: bool = True  # `docker stop` frees 100% RAM/CPU/GPU; `docker start` re-enables
    hourly_check_enabled: bool = True
    hourly_check_interval_min: int = Field(default=60, ge=5, le=1440)
    hourly_cheap_models: dict[str, str] = Field(
        default_factory=lambda: {
            "claude": "claude-haiku-4-5",
            "gemini": "gemini-2.5-flash-lite",
        }
    )


class LauncherConfig(BaseModel):
    """What `vanilla start` (the desktop shortcut) does each time it opens."""

    check_updates: bool = True  # look whether a newer Vanilla was published; installs only when asked
    start_docker: bool = True  # start Docker in the background when it is installed but not running


class ManagedLibrarianConfig(BaseModel):
    """The GPU Librarian that Vanilla itself installs and starts on this computer."""

    enabled: bool | None = None  # None = not asked yet; True = installed and started by Vanilla; False = declined
    repo_url: str = ""  # empty = the `librarian-mcp` sibling of the repository Vanilla was cloned from
    autostart: bool = True  # start it in the background whenever Vanilla opens


class StudioConfig(BaseModel):
    """Cloud model preferences for Vanilla Studio & hand-off notes.

    Defaults to Claude Sonnet (and Gemini Flash on Gemini) so brainstorming and
    OpenSpec hand-off notes never burn heavy reasoning allowances (Opus/Fable).
    """

    notes_models: dict[str, str] = Field(
        default_factory=lambda: {
            "claude": "sonnet",
            "gemini": "gemini-2.5-flash",
        }
    )


class UserProfile(BaseModel):
    owner_name: str = ""
    about: str = ""
    age: int | None = None
    experience_level: ExperienceLevel = ExperienceLevel.NORMAL
    plain_language: bool = True
    primary_agent: AgentName = AgentName.CLAUDE
    enabled_agents: list[AgentName] = Field(default_factory=lambda: [AgentName.CLAUDE, AgentName.GEMINI])
    auto_failover: bool = True
    objectives: list[str] = Field(default_factory=list)
    autonomy_notes: str = "Ask before releases, destructive deletes, or changing protected configs."


class VanillaConfig(BaseModel):
    version: int = 1
    onboarded: bool = False
    user: UserProfile = Field(default_factory=UserProfile)
    environment: EnvironmentProfile = Field(default_factory=EnvironmentProfile)
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    active_project: str = ""
    projects: dict[str, ProjectConfig] = Field(default_factory=dict)
    project: ProjectConfig | None = None
    lanes: list[LaneConfig] = Field(default_factory=list)
    weekly_routine: WeeklyRoutineConfig = Field(default_factory=WeeklyRoutineConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    researcher: ResearcherConfig = Field(default_factory=ResearcherConfig)
    accountant: AccountantConfig = Field(default_factory=AccountantConfig)
    metrics: MetricsConfig = Field(default_factory=MetricsConfig)
    resource_guard: ResourceGuardConfig = Field(default_factory=ResourceGuardConfig)
    local_runners: LocalRunnersConfig = Field(default_factory=LocalRunnersConfig)
    launcher: LauncherConfig = Field(default_factory=LauncherConfig)
    managed_librarian: ManagedLibrarianConfig = Field(default_factory=ManagedLibrarianConfig)
    studio: StudioConfig = Field(default_factory=StudioConfig)

    @model_validator(mode="after")
    def _sync_projects_registry(self) -> VanillaConfig:
        """Keep `project`/`lanes` and multi-project `projects`/`active_project` strictly synchronized."""
        if self.project is not None:
            if not self.project.lanes and self.lanes:
                self.project.lanes = list(self.lanes)
            if self.project.name not in self.projects:
                self.projects[self.project.name] = self.project
            if not self.active_project:
                self.active_project = self.project.name

        if self.active_project and self.active_project in self.projects:
            active = self.projects[self.active_project]
            self.project = active
            if self.lanes and not active.lanes:
                active.lanes = list(self.lanes)
            else:
                self.lanes = list(active.lanes)
        elif self.projects:
            first_name = next(iter(self.projects))
            self.active_project = first_name
            self.project = self.projects[first_name]
            self.lanes = list(self.project.lanes)
        return self

    def _commit_active_lanes(self) -> None:
        if self.active_project and self.active_project in self.projects:
            self.projects[self.active_project].lanes = list(self.lanes)
        if self.project is not None:
            self.project.lanes = list(self.lanes)

    def get_project(self, name: str | None = None) -> ProjectConfig | None:
        if not name:
            return self.project
        if name in self.projects:
            return self.projects[name]
        # Allow case-insensitive or slug lookup
        target_slug = slugify_project_name(name)
        for p in self.projects.values():
            if p.name.lower() == name.lower() or slugify_project_name(p.name) == target_slug:
                return p
        return None

    def list_projects(self) -> list[ProjectConfig]:
        return list(self.projects.values())

    def register_project(
        self,
        proj: ProjectConfig,
        *,
        lanes: list[LaneConfig] | None = None,
        activate: bool = True,
    ) -> ProjectConfig:
        """Register a new project (or update existing by name) enforcing strictly one project per repo."""
        self._commit_active_lanes()
        new_slug = slugify_project_name(proj.name)
        new_path = _canonical_repo_path(proj.path) if proj.path else ""
        new_remote = _canonical_remote(proj.remote) if proj.remote else ""
        for existing in self.projects.values():
            if existing.name == proj.name or slugify_project_name(existing.name) == new_slug:
                continue
            if new_path and existing.path and _canonical_repo_path(existing.path) == new_path:
                raise ValueError(
                    f"Repository folder '{proj.path}' is already registered as project '{existing.name}'. "
                    f"Vanilla enforces one project per repository — switch to it with `vanilla projects use {existing.name}`."
                )
            if new_remote and existing.remote and _canonical_remote(existing.remote) == new_remote:
                raise ValueError(
                    f"Git repository '{proj.remote}' is already registered as project '{existing.name}'. "
                    f"Vanilla enforces one project per repository — switch to it with `vanilla projects use {existing.name}`."
                )
        if lanes is not None:
            proj.lanes = list(lanes)
        elif not proj.lanes and proj.name in self.projects:
            proj.lanes = list(self.projects[proj.name].lanes)
        self.projects[proj.name] = proj
        if activate or not self.active_project:
            self.active_project = proj.name
            self.project = proj
            self.lanes = list(proj.lanes)
        return proj

    def find_project_for_path(self, path: str | Path) -> ProjectConfig | None:
        """Return the single Vanilla project that owns `path` (repo root, subdirectory, lane, or coordinator folder)."""
        target = _canonical_repo_path(str(path))
        best: tuple[int, ProjectConfig] | None = None
        for proj in self.projects.values():
            roots = [proj.path, proj.coordinator_folder, *(ln.folder for ln in proj.lanes)]
            for raw in roots:
                if not raw:
                    continue
                root = _canonical_repo_path(raw)
                if target == root or target.startswith(root + os.sep):
                    if best is None or len(root) > best[0]:
                        best = (len(root), proj)
        return best[1] if best else None

    def use_project(self, name: str) -> ProjectConfig:
        """Switch active project, preserving the previous project's lanes and loading the target's."""
        target = self.get_project(name)
        if not target:
            known = ", ".join(self.projects.keys()) or "(none)"
            raise KeyError(f"Project '{name}' not found. Registered projects: {known}")
        self._commit_active_lanes()
        self.active_project = target.name
        self.project = target
        self.lanes = list(target.lanes)
        return target

    def remove_project(self, name: str) -> ProjectConfig:
        """Unregister a project (never deletes the user's code folder on disk)."""
        target = self.get_project(name)
        if not target:
            raise KeyError(f"Project '{name}' not found.")
        self._commit_active_lanes()
        removed = self.projects.pop(target.name)
        if self.active_project == removed.name:
            if self.projects:
                nxt = next(iter(self.projects.values()))
                self.active_project = nxt.name
                self.project = nxt
                self.lanes = list(nxt.lanes)
            else:
                self.active_project = ""
                self.project = None
                self.lanes = []
        return removed

    def project_slug(self, name: str | None = None) -> str | None:
        proj = self.get_project(name)
        return slugify_project_name(proj.name) if proj else None

    def librarian_db_path(
        self, project_name: str | None = None, *, home: Path | None = None
    ) -> Path | None:
        """Return the isolated SQLite library path (`~/.vanilla/librarian/<slug>.sqlite`) for a project."""
        slug = self.project_slug(project_name)
        if not slug:
            return None
        return (home or vanilla_home()) / "librarian" / f"{slug}.sqlite"

    def project_state_dir(
        self, project_name: str | None = None, *, home: Path | None = None
    ) -> Path:
        """Return isolated per-project state dir (`~/.vanilla/projects/<slug>/`) when a project is active."""
        resolved_home = home or vanilla_home()
        slug = self.project_slug(project_name)
        if not slug:
            return resolved_home
        d = resolved_home / "projects" / slug
        d.mkdir(parents=True, exist_ok=True)
        return d

    def get_lane(self, name: str) -> LaneConfig | None:
        for lane in self.lanes:
            if lane.name == name:
                return lane
        return None

    def add_lane(self, lane: LaneConfig) -> None:
        if any(existing.name == lane.name for existing in self.lanes):
            raise ValueError(f"Lane '{lane.name}' already exists.")
        self.lanes.append(lane)
        self._commit_active_lanes()

    def remove_lane(self, name: str) -> LaneConfig:
        for idx, lane in enumerate(self.lanes):
            if lane.name == name:
                removed = self.lanes.pop(idx)
                self._commit_active_lanes()
                return removed
        raise KeyError(f"Lane '{name}' does not exist.")

    def effective_agent(self, override: AgentName | None = None) -> AgentName:
        return override or self.user.primary_agent

    def switch_agent(
        self,
        target: AgentName,
        *,
        lane_name: str | None = None,
        update_all_lanes: bool = False,
    ) -> list[str]:
        """Switch active AI CLI globally or for a single lane. Returns list of updated scopes."""
        if target not in self.user.enabled_agents:
            self.user.enabled_agents.append(target)
        changed: list[str] = []
        if lane_name:
            lane = self.get_lane(lane_name)
            if not lane:
                raise KeyError(f"Lane '{lane_name}' does not exist.")
            lane.agent = target
            changed.append(f"lane:{lane.name}")
            return changed

        self.user.primary_agent = target
        changed.append("primary")
        if update_all_lanes:
            for lane in self.lanes:
                lane.agent = target
                changed.append(f"lane:{lane.name}")
        return changed

    def fallback_for(
        self, current: AgentName, lane: LaneConfig | None = None
    ) -> AgentName | None:
        """Return alternate AI CLI when allowance/rate limits hit, or None if disabled."""
        if lane and lane.fallback_agent and lane.fallback_agent != current:
            return lane.fallback_agent
        if not self.user.auto_failover:
            return None
        for cand in self.user.enabled_agents:
            if cand != current:
                return cand
        return None

    def behavior_preset(self) -> BehaviorPreset:
        pt = self.project.project_type if self.project else ProjectType.GREENFIELD
        return preset_for(pt)


def vanilla_home() -> Path:
    """Return Vanilla's runtime state directory (defaults to `~/.vanilla`)."""
    raw = os.environ.get("VANILLA_HOME")
    path = Path(raw).expanduser() if raw else Path.home() / ".vanilla"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path(home: Path | None = None) -> Path:
    return (home or vanilla_home()) / "config.yaml"


def load_config(home: Path | None = None) -> VanillaConfig:
    path = config_path(home)
    if not path.exists():
        return VanillaConfig()
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return VanillaConfig.model_validate(raw)


def save_config(cfg: VanillaConfig, home: Path | None = None) -> Path:
    cfg._commit_active_lanes()
    path = config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = cfg.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path
