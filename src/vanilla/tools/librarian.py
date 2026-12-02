"""Built-in lightweight Librarian (SQLite FTS5 + symbol outlines + git co-change history).

Zero GPU or PyTorch required out of the box so any developer can clone Vanilla and use
denoising search immediately. Also supports proxying to an external GPU librarian-mcp
HTTP server when configured.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from vanilla.config import BehaviorPreset, ProjectType, preset_for

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".next",
    "dist", "build", "target", ".pytest_cache", ".ruff_cache", ".vanilla",
    "modern-web-guidance",  # stored once on its own isolated Librarian shelf, never duplicated per project
}
DOC_EXTS = {".md", ".rst", ".txt"}
CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs",
    ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".rb", ".php",
    ".sh", ".ps1", ".sql", ".yaml", ".yml", ".toml", ".json",
}
TEST_PATTERNS = ("test_", "_test.", ".test.", ".spec.", "/tests/", "/test/", "/e2e/")

SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:async\s*)?\("),
    re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^\s*func\s+(?:\([^)]+\)\s+)?([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^(#{1,4})\s+(.+)$"),  # Markdown headings
]


def _classify_kind(rel_path: str) -> str:
    low = "/" + rel_path.replace("\\", "/").lower()
    if "/openspec/" in low or "/specs/" in low:
        return "spec"
    if any(pat in low for pat in TEST_PATTERNS):
        return "test"
    if Path(rel_path).suffix.lower() in DOC_EXTS:
        return "doc"
    return "app"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            n_lines INTEGER NOT NULL,
            content TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
            path,
            kind,
            content,
            tokenize='porter unicode61'
        );
        CREATE TABLE IF NOT EXISTS symbols (
            path TEXT NOT NULL,
            name TEXT NOT NULL,
            line_no INTEGER NOT NULL,
            signature TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
        CREATE TABLE IF NOT EXISTS commits (
            sha TEXT PRIMARY KEY,
            ts INTEGER NOT NULL,
            subject TEXT NOT NULL,
            files_csv TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS commits_fts USING fts5(
            sha,
            subject,
            files_csv,
            tokenize='porter unicode61'
        );
        """
    )
    return con


def extract_outline(content: str) -> list[tuple[int, str, str]]:
    """Return list of (line_no, symbol_name, signature_line)."""
    out: list[tuple[int, str, str]] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        for pat in SYMBOL_PATTERNS:
            m = pat.match(line)
            if m:
                name = m.group(2).strip() if m.lastindex and m.lastindex >= 2 else m.group(1).strip()
                out.append((idx, name, line.strip()[:120]))
                break
    return out


class BuiltinLibrarian:
    """Lightweight local repository or reference-shelf index for denoising search."""

    def __init__(
        self,
        repo_path: Path,
        db_path: Path,
        preset: BehaviorPreset | None = None,
        *,
        is_shelf: bool = False,
    ):
        self.repo_path = repo_path.expanduser().resolve()
        self.db_path = db_path
        # Reference shelves (like 212-page modern-web-guidance) always default to `mature` surgical caps.
        self.preset = preset or preset_for(ProjectType.MATURE if is_shelf else ProjectType.GREENFIELD)
        self.is_shelf = is_shelf

    def refresh(self, max_file_kb: int = 300, max_commits: int = 300) -> dict[str, int]:
        if not self.repo_path.exists():
            raise FileNotFoundError(f"Repository path does not exist: {self.repo_path}")
        con = _connect(self.db_path)
        indexed = 0
        unchanged = 0
        removed = 0
        seen: set[str] = set()
        try:
            existing = {
                row["path"]: row["sha256"]
                for row in con.execute("SELECT path, sha256 FROM files").fetchall()
            }
            for root, dirs, filenames in os.walk(self.repo_path):
                skip = SKIP_DIRS - {"modern-web-guidance"} if self.is_shelf else SKIP_DIRS
                dirs[:] = [d for d in dirs if d not in skip]
                for fname in filenames:
                    full = Path(root) / fname
                    ext = full.suffix.lower()
                    if ext not in CODE_EXTS and ext not in DOC_EXTS:
                        continue
                    try:
                        if full.stat().st_size > max_file_kb * 1024:
                            continue
                        raw = full.read_bytes()
                    except OSError:
                        continue
                    rel = full.relative_to(self.repo_path).as_posix()
                    seen.add(rel)
                    digest = hashlib.sha256(raw).hexdigest()
                    if existing.get(rel) == digest:
                        unchanged += 1
                        continue
                    text = raw.decode("utf-8", errors="replace")
                    kind = "doc" if self.is_shelf else _classify_kind(rel)
                    n_lines = text.count("\n") + 1
                    con.execute("DELETE FROM files WHERE path = ?", (rel,))
                    con.execute("DELETE FROM files_fts WHERE path = ?", (rel,))
                    con.execute("DELETE FROM symbols WHERE path = ?", (rel,))
                    con.execute(
                        "INSERT INTO files(path, kind, sha256, n_lines, content) VALUES (?, ?, ?, ?, ?)",
                        (rel, kind, digest, n_lines, text),
                    )
                    con.execute(
                        "INSERT INTO files_fts(path, kind, content) VALUES (?, ?, ?)",
                        (rel, kind, text),
                    )
                    for line_no, sym_name, sig in extract_outline(text):
                        con.execute(
                            "INSERT INTO symbols(path, name, line_no, signature) VALUES (?, ?, ?, ?)",
                            (rel, sym_name, line_no, sig),
                        )
                    indexed += 1

            for old_path in set(existing) - seen:
                con.execute("DELETE FROM files WHERE path = ?", (old_path,))
                con.execute("DELETE FROM files_fts WHERE path = ?", (old_path,))
                con.execute("DELETE FROM symbols WHERE path = ?", (old_path,))
                removed += 1

            commits_indexed = 0 if self.is_shelf else self._index_git_history(con, max_commits=max_commits)
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('indexed_at', ?)",
                (datetime.now(UTC).isoformat(timespec="seconds"),),
            )
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('repo_path', ?)",
                (str(self.repo_path),),
            )
            con.commit()
            return {
                "indexed": indexed,
                "unchanged": unchanged,
                "removed": removed,
                "commits_indexed": commits_indexed,
            }
        finally:
            con.close()

    def _index_git_history(self, con: sqlite3.Connection, max_commits: int = 300) -> int:
        if not (self.repo_path / ".git").exists():
            return 0
        try:
            proc = subprocess.run(
                [
                    "git",
                    "log",
                    f"-n{max_commits}",
                    "--name-only",
                    "--pretty=format:===COMMIT===%H%x1f%ct%x1f%s",
                ],
                cwd=str(self.repo_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return 0
        if proc.returncode != 0:
            return 0

        existing = {row["sha"] for row in con.execute("SELECT sha FROM commits").fetchall()}
        added = 0
        for block in proc.stdout.split("===COMMIT==="):
            block = block.strip()
            if not block:
                continue
            lines = block.splitlines()
            parts = lines[0].split("\x1f")
            if len(parts) < 3:
                continue
            sha, ts_str, subject = parts[0], parts[1], parts[2]
            if sha in existing:
                continue
            touched = [ln.strip() for ln in lines[1:] if ln.strip()]
            files_csv = ",".join(touched[:50])
            ts = int(ts_str) if ts_str.isdigit() else 0
            con.execute(
                "INSERT OR REPLACE INTO commits(sha, ts, subject, files_csv) VALUES (?, ?, ?, ?)",
                (sha, ts, subject, files_csv),
            )
            con.execute(
                "INSERT INTO commits_fts(sha, subject, files_csv) VALUES (?, ?, ?)",
                (sha, subject, files_csv),
            )
            added += 1
        return added

    def _fts_query(self, raw_query: str) -> str:
        tokens = re.findall(r"[A-Za-z0-9_]+", raw_query)
        if not tokens:
            return '""'
        return " OR ".join(f'"{t}"' for t in tokens[:12])

    def _excerpt(self, content: str, query: str) -> tuple[int, int, str]:
        lines = content.splitlines()
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", query) if len(t) >= 2]
        best_idx = 0
        best_score = -1
        for i, line in enumerate(lines):
            low = line.lower()
            score = sum(1 for t in tokens if t in low)
            if score > best_score:
                best_score = score
                best_idx = i
        half = max(3, self.preset.librarian_excerpt_lines // 2)
        start = max(0, best_idx - half)
        end = min(len(lines), start + self.preset.librarian_excerpt_lines)
        snippet = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(start + 1, end + 1))
        return start + 1, end, snippet

    def search_files(
        self,
        query: str,
        *,
        kinds: tuple[str, ...] | None = None,
        exclude_tests: bool = True,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        if not self.db_path.exists():
            return []
        max_hits = limit or self.preset.librarian_max_hits
        fts_q = self._fts_query(query)
        con = _connect(self.db_path)
        try:
            rows = con.execute(
                """
                SELECT f.path, f.kind, f.content, bm25(files_fts) AS rank
                FROM files_fts
                JOIN files f ON f.path = files_fts.path
                WHERE files_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_q, max_hits * 4),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            con.close()

        hits: list[dict[str, object]] = []
        for row in rows:
            if kinds and row["kind"] not in kinds:
                continue
            if exclude_tests and row["kind"] == "test":
                continue
            start_l, end_l, snippet = self._excerpt(row["content"], query)
            hits.append(
                {
                    "path": row["path"],
                    "kind": row["kind"],
                    "lines": f"L{start_l}-L{end_l}",
                    "excerpt": snippet,
                }
            )
            if len(hits) >= max_hits:
                break
        return hits

    def search_specs(self, query: str, limit: int | None = None) -> list[dict[str, object]]:
        """Search OpenSpec proposals, requirements, and scenarios."""
        return self.search_files(query, kinds=("spec",), exclude_tests=False, limit=limit)

    def find_callers(self, name: str, limit: int = 15) -> list[dict[str, object]]:
        """Find call sites for `name` across indexed code/tests, excluding its own definition line."""
        clean = name.strip()
        if not clean or not self.db_path.exists():
            return []
        fts_q = self._fts_query(clean)
        con = _connect(self.db_path)
        try:
            rows = con.execute(
                """
                SELECT f.path, f.kind, f.content
                FROM files_fts
                JOIN files f ON f.path = files_fts.path
                WHERE files_fts MATCH ? AND f.kind IN ('app', 'code', 'test')
                ORDER BY bm25(files_fts)
                LIMIT ?
                """,
                (fts_q, max(limit * 3, 25)),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            con.close()

        call_re = re.compile(rf"\b{re.escape(clean)}\s*\(")
        def_re = re.compile(rf"^\s*(?:async\s+)?(?:def|class|function|fn|func)\s+{re.escape(clean)}\b")
        hits: list[dict[str, object]] = []
        for row in rows:
            for idx, line in enumerate(row["content"].splitlines(), start=1):
                if def_re.match(line):
                    continue
                if call_re.search(line):
                    hits.append(
                        {
                            "path": row["path"],
                            "kind": row["kind"],
                            "line_no": idx,
                            "line": line.strip()[:160],
                        }
                    )
                    if len(hits) >= limit:
                        return hits
        return hits

    def find_symbol(self, name: str, limit: int = 12) -> list[dict[str, object]]:
        if not self.db_path.exists():
            return []
        con = _connect(self.db_path)
        try:
            rows = con.execute(
                "SELECT path, name, line_no, signature FROM symbols WHERE name LIKE ? ORDER BY (name = ?) DESC, path LIMIT ?",
                (f"%{name}%", name, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def file_outline(self, rel_path: str) -> list[dict[str, object]]:
        if not self.db_path.exists():
            return []
        norm = rel_path.replace("\\", "/")
        con = _connect(self.db_path)
        try:
            rows = con.execute(
                "SELECT line_no, name, signature FROM symbols WHERE path = ? ORDER BY line_no",
                (norm,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    def search_history(self, query: str, limit: int = 8) -> list[dict[str, object]]:
        if not self.db_path.exists():
            return []
        fts_q = self._fts_query(query)
        con = _connect(self.db_path)
        try:
            rows = con.execute(
                """
                SELECT c.sha, c.ts, c.subject, c.files_csv
                FROM commits_fts
                JOIN commits c ON c.sha = commits_fts.sha
                WHERE commits_fts MATCH ?
                ORDER BY bm25(commits_fts)
                LIMIT ?
                """,
                (fts_q, limit),
            ).fetchall()
            return [
                {
                    "sha": r["sha"][:8],
                    "date": datetime.fromtimestamp(r["ts"], UTC).strftime("%Y-%m-%d") if r["ts"] else "",
                    "subject": r["subject"],
                    "files": [f for f in r["files_csv"].split(",") if f][:8],
                }
                for r in rows
            ]
        except sqlite3.OperationalError:
            return []
        finally:
            con.close()

    def related_files(self, rel_path: str, limit: int = 8) -> list[dict[str, object]]:
        """Return files that most often change together with `rel_path` in git history."""
        if not self.db_path.exists():
            return []
        norm = rel_path.replace("\\", "/")
        con = _connect(self.db_path)
        try:
            rows = con.execute("SELECT files_csv FROM commits WHERE files_csv LIKE ?", (f"%{norm}%",)).fetchall()
        finally:
            con.close()
        counts: Counter[str] = Counter()
        for r in rows:
            files = [f.strip() for f in r["files_csv"].split(",") if f.strip()]
            if norm not in files:
                continue
            for other in files:
                if other != norm:
                    counts[other] += 1
        return [{"path": p, "co_changes": n} for p, n in counts.most_common(limit)]

    def status(self) -> dict[str, object]:
        if not self.db_path.exists():
            return {
                "indexed": False,
                "repo_path": str(self.repo_path),
                "posture": self.preset.project_type.value,
                "zoom_in_recommended": self.preset.use_librarian_zoom_in,
            }
        con = _connect(self.db_path)
        try:
            file_count = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            line_count = con.execute("SELECT COALESCE(SUM(n_lines), 0) FROM files").fetchone()[0]
            symbol_count = con.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            commit_count = con.execute("SELECT COUNT(*) FROM commits").fetchone()[0]
            indexed_at = con.execute("SELECT value FROM meta WHERE key='indexed_at'").fetchone()
            return {
                "indexed": True,
                "repo_path": str(self.repo_path),
                "posture": self.preset.project_type.value,
                "zoom_in_recommended": self.preset.use_librarian_zoom_in,
                "files": file_count,
                "lines": line_count,
                "symbols": symbol_count,
                "commits": commit_count,
                "indexed_at": indexed_at["value"] if indexed_at else None,
            }
        finally:
            con.close()
