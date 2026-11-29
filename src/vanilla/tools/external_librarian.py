"""Bridge to an external GPU Librarian (librarian-mcp: embeddings + reranker over HTTP MCP).

Vanilla's own Librarian tools forward to that server when `tools.librarian_mode` is `external`
and the server answers for this project. In every other case — server not running, project not
indexed there, an error, a timeout — the caller gets `None` and uses the built-in keyword
Librarian. Nothing here raises, so a laptop without the GPU server keeps working unchanged.

Only the Python standard library is used: the server speaks stateless JSON over HTTP, so one
POST per tool call is enough.
"""

from __future__ import annotations

import ipaddress
import json
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from vanilla.config import VanillaConfig

HEALTH_TIMEOUT_SEC = 1.5
DEFAULT_CALL_TIMEOUT_SEC = 90.0  # the first search after an idle period loads the models onto the GPU
UNREACHABLE_CACHE_SEC = 60.0
NOT_SERVED_CACHE_SEC = 300.0
HEALTH_CACHE_SEC = 60.0

# How librarian-mcp says "I do not serve this project". Matched on short answers only.
_NOT_SERVED_MARKERS = ("is not indexed by the librarian", "say which repository", "unknown repo")
_ERROR_PREFIX = "librarian error:"

HttpFn = Callable[[str, dict[str, Any] | None, float], Any]
"""(url, JSON body or None for GET, timeout seconds) -> parsed JSON. Raises OSError/ValueError on failure."""

# Shared across instances in one process, so a server that is down is not retried on every search.
_unreachable_until: dict[str, float] = {}
_not_served_until: dict[tuple[str, str], float] = {}
_health_cache: dict[str, tuple[float, ExternalStatus]] = {}


@dataclass
class ExternalStatus:
    reachable: bool
    repos: list[str] = field(default_factory=list)
    engine: dict[str, Any] = field(default_factory=dict)
    detail: str = ""


def reset_caches() -> None:
    """Forget what was learned about servers (used by tests and after a mode switch)."""
    _unreachable_until.clear()
    _not_served_until.clear()
    _health_cache.clear()


def _http_json(url: str, body: dict[str, Any] | None, timeout: float) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(  # noqa: S310 - the URL comes from the owner's own config
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        raw = response.read().decode("utf-8", errors="replace")
        content_type = response.headers.get("Content-Type", "")
    if "text/event-stream" in content_type:
        # Some MCP servers answer as a one-event stream: the JSON is on the last `data:` line.
        payloads = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
        raw = payloads[-1] if payloads else ""
    return json.loads(raw)


def is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _base_url(mcp_url: str) -> str:
    parts = urlsplit(mcp_url)
    return f"{parts.scheme}://{parts.netloc}"


def _declined(text: str) -> bool:
    """True when the server's answer means "use something else", not a search result."""
    stripped = text.strip()
    if not stripped:
        return True
    low = stripped.lower()
    if low.startswith(_ERROR_PREFIX):
        return True
    return len(stripped.splitlines()) <= 2 and any(marker in low for marker in _NOT_SERVED_MARKERS)


class ExternalLibrarian:
    """One project's view of an external Librarian server."""

    def __init__(
        self,
        mcp_url: str,
        *,
        repo: str,
        timeout_sec: float = DEFAULT_CALL_TIMEOUT_SEC,
        http_fn: HttpFn | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.mcp_url = mcp_url
        self.repo = repo
        self.timeout_sec = timeout_sec
        self._http = http_fn or _http_json
        self._clock = clock
        self._request_id = 0

    def health(self, *, use_cache: bool = True) -> ExternalStatus:
        """Ask the server's `/health` route what it serves. Never raises."""
        now = self._clock()
        cached = _health_cache.get(self.mcp_url)
        if use_cache and cached and now - cached[0] < HEALTH_CACHE_SEC:
            return cached[1]
        try:
            data = self._http(_base_url(self.mcp_url) + "/health", None, HEALTH_TIMEOUT_SEC)
        except (OSError, ValueError):
            status = ExternalStatus(False, detail=f"not running (nothing answers at {self.mcp_url})")
        else:
            if isinstance(data, dict) and data.get("ok") and isinstance(data.get("repos"), list):
                engine = data.get("engine")
                status = ExternalStatus(
                    True,
                    repos=[str(r) for r in data["repos"]],
                    engine=engine if isinstance(engine, dict) else {},
                    detail=f"running at {self.mcp_url}",
                )
                _unreachable_until.pop(self.mcp_url, None)
            else:
                status = ExternalStatus(False, detail=f"something else answers at {self.mcp_url}; it is not a Librarian")
        _health_cache[self.mcp_url] = (now, status)
        return status

    def call(self, tool: str, arguments: dict[str, Any], *, repo: str | None = None) -> str | None:
        """Run one Librarian tool on the server.

        Returns its text answer, or None when the built-in Librarian should answer instead.
        """
        target = repo or self.repo
        now = self._clock()
        if _unreachable_until.get(self.mcp_url, 0.0) > now:
            return None
        if _not_served_until.get((self.mcp_url, target), 0.0) > now:
            return None

        self._request_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": {**{k: v for k, v in arguments.items() if v is not None}, "repo": target},
            },
        }
        try:
            reply = self._http(self.mcp_url, payload, self.timeout_sec)
        except (OSError, ValueError):
            _unreachable_until[self.mcp_url] = self._clock() + UNREACHABLE_CACHE_SEC
            return None

        result = reply.get("result") if isinstance(reply, dict) else None
        if not isinstance(result, dict) or result.get("isError"):
            return None
        text = "\n".join(
            str(part.get("text", ""))
            for part in result.get("content") or []
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
        if _declined(text):
            if not text.lower().startswith(_ERROR_PREFIX):
                _not_served_until[(self.mcp_url, target)] = self._clock() + NOT_SERVED_CACHE_SEC
            return None
        return text

    def serves_project(self) -> bool:
        """True when the server answers for this project (a cheap status call, cached like any other)."""
        return self.call("index_status", {}) is not None


def external_librarian_for(
    cfg: VanillaConfig,
    *,
    http_fn: HttpFn | None = None,
) -> ExternalLibrarian | None:
    """The external Librarian for the configured project, or None when it must not be used.

    On this computer the project is named by its folder, which the server matches to an indexed
    repository or shelf. A server on another machine cannot see local folders, so it is given
    the project's git remote instead — and is skipped when the project has none.
    """
    if cfg.tools.librarian_mode != "external" or not cfg.project:
        return None
    url = cfg.tools.external_librarian_url.strip()
    if not url:
        return None
    if cfg.tools.external_librarian_repo.strip():
        repo = cfg.tools.external_librarian_repo.strip()  # the collection's own name: never guessed
    elif is_loopback_url(url):
        repo = str(Path(cfg.project.path).expanduser())
    elif cfg.project.remote:
        repo = cfg.project.remote
    else:
        return None
    return ExternalLibrarian(url, repo=repo, http_fn=http_fn)


def probe_librarian_server(mcp_url: str, *, http_fn: HttpFn | None = None) -> ExternalStatus:
    """Is a Librarian server running at this address? A single read-only `GET /health`."""
    return ExternalLibrarian(mcp_url, repo="", http_fn=http_fn).health(use_cache=False)


def describe_librarian(cfg: VanillaConfig, *, http_fn: HttpFn | None = None) -> tuple[str, str]:
    """Which Librarian is answering right now, as (state, plain-English sentence).

    States: "disabled", "keyword" (built-in by choice), "gpu" (the GPU Librarian answers),
    "fallback" (GPU Librarian chosen, but keyword search is answering for the stated reason).
    """
    mode = cfg.tools.librarian_mode
    if mode == "disabled":
        return "disabled", "The Librarian is switched off; agents read files directly."
    if mode == "builtin":
        return "keyword", "Built-in keyword search."
    external = external_librarian_for(cfg, http_fn=http_fn)
    if external is None:
        reason = (
            "no project is configured yet"
            if not cfg.project
            else "the GPU Librarian is on another computer and this project has no git remote to name it by"
        )
        return "fallback", f"Keyword search is answering, because {reason}."
    server = external.health(use_cache=False)
    if not server.reachable:
        return "fallback", f"Keyword search is answering, because the GPU Librarian is {server.detail}."
    if not external.serves_project():
        return (
            "fallback",
            "Keyword search is answering: the GPU Librarian is running but does not index this project yet "
            f"(it indexes: {', '.join(server.repos) or 'nothing'}). Add the project to the Librarian's `repos.yaml`.",
        )
    gpu = server.engine.get("gpu")
    return "gpu", "The GPU Librarian (embeddings + reranker) is answering for this project" + (
        f" on {gpu}." if gpu else "."
    )
