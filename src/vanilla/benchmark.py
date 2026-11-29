"""Swiss-Clock Hardware & Librarian Feasibility Benchmark.

Measures real host performance (SQLite FTS5 indexing/query latency, dense vector scoring
throughput on CUDA/MPS/CPU, and local disk I/O) in under ~1 second with zero large downloads,
then selects the highest-excellence Librarian profile that improves token consumption and
agent output quality WITHOUT degrading host responsiveness or retrieval precision.

Profiles:
  1. `hybrid-gpu-full`    — Hardware-accelerated CUDA/MPS (FTS5 + semantic chunking + dense
                            vectors + reranking). Chosen by default whenever GPU + RAM + I/O pass.
  2. `hybrid-cpu-light`   — FTS5 + AST/semantic chunking + lightweight quantized ONNX CPU vectors.
                            Chosen when no qualifying GPU exists, but CPU/RAM/disk pass cleanly.
  3. `fts5-symbol-exact`  — Zero-GPU SQLite FTS5 + exact symbol outlines + git co-change.
                            Chosen whenever embeddings would choke RAM, stall I/O, or degrade speed.
"""

from __future__ import annotations

import math
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from vanilla.config import HardwareProfile, LibrarianBenchmarkResult, LibrarianProfile
from vanilla.tools.clock import clock_now

# Quality-first Swiss-clock thresholds (never enable a stack that degrades agent quality or speed)
MIN_GPU_VRAM_MB = 6144      # >= 6 GB VRAM needed for smooth local embeddings + reranker alongside IDE/OS
MIN_GPU_RAM_GB = 16.0       # >= 16 GB system RAM for GPU hybrid stack
MIN_CPU_HYBRID_RAM_GB = 12.0
MIN_CPU_HYBRID_CORES = 4
MIN_DISK_IO_MB_S = 40.0     # Avoid vector index stalls on slow drives / remote mounts
MAX_GPU_RANK_MS = 25.0      # 2,000 x 384-d cosine score must stay snappy (<= 25ms)
MAX_CPU_NUMPY_RANK_MS = 120.0
MAX_FTS5_QUERY_MS = 15.0


def _bench_fts5(work_dir: Path) -> tuple[float, float]:
    """Measure real SQLite FTS5 indexing (200 synthetic code chunks) and query latency (40 queries)."""
    db_path = work_dir / "bench-fts5.sqlite"
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE VIRTUAL TABLE chunks USING fts5(path, symbol, body)")
        rows = [
            (
                f"src/module_{i % 25}.py",
                f"def compute_schedule_slot_{i}(ward_id, shift_date)",
                f"Compute deterministic coverage for ward {i % 12} with fallback constraint validation "
                f"and token budget check {i * 17} for hospital scheduler lane {i % 4}.",
            )
            for i in range(200)
        ]
        t0 = time.perf_counter()
        con.executemany("INSERT INTO chunks(path, symbol, body) VALUES (?, ?, ?)", rows)
        con.commit()
        index_ms = (time.perf_counter() - t0) * 1000.0

        queries = [
            "compute_schedule_slot_42",
            "coverage constraint validation",
            "hospital scheduler lane",
            "token budget check",
        ]
        latencies: list[float] = []
        for i in range(40):
            q = queries[i % len(queries)]
            q0 = time.perf_counter()
            con.execute(
                "SELECT path, symbol FROM chunks WHERE chunks MATCH ? LIMIT 8",
                (q,),
            ).fetchall()
            latencies.append((time.perf_counter() - q0) * 1000.0)
        latencies.sort()
        median_query_ms = latencies[len(latencies) // 2]
        return round(index_ms, 2), round(median_query_ms, 3)
    finally:
        con.close()


def _bench_vector_scoring(preferred_device: str) -> tuple[str, float, int]:
    """Measure real 384-dim dense cosine-similarity throughput (scaled to 2,000 chunks).

    Uses PyTorch CUDA/MPS if installed, else NumPy BLAS if installed, else pure Python stdlib.
    Never downloads models or allocates large VRAM buffers.
    """
    dim = 384
    target_n = 2000

    # 1. Try PyTorch GPU (CUDA or MPS) if already installed
    if preferred_device in ("cuda", "mps"):
        try:
            import torch  # type: ignore[import-not-found]

            use_cuda = preferred_device == "cuda" and torch.cuda.is_available()
            use_mps = (
                preferred_device == "mps"
                and hasattr(torch.backends, "mps")
                and torch.backends.mps.is_available()
            )
            if use_cuda or use_mps:
                dev = "cuda" if use_cuda else "mps"
                mat = torch.randn((target_n, dim), device=dev, dtype=torch.float32)
                q = torch.randn((dim,), device=dev, dtype=torch.float32)
                # Warmup once so kernel compilation doesn't skew latency
                _ = torch.mv(mat, q)
                if use_cuda:
                    torch.cuda.synchronize()
                else:
                    torch.mps.synchronize()

                t0 = time.perf_counter()
                for _ in range(10):
                    _ = torch.mv(mat, q)
                if use_cuda:
                    torch.cuda.synchronize()
                else:
                    torch.mps.synchronize()
                ms = ((time.perf_counter() - t0) * 1000.0) / 10.0
                vps = int(target_n / max(ms / 1000.0, 1e-6))
                return f"torch-{dev}", round(ms, 3), vps
        except Exception:
            pass

    # 2. Try NumPy BLAS CPU if installed
    try:
        import numpy as np  # type: ignore[import-not-found]

        rng = np.random.default_rng(42)
        mat = rng.standard_normal((target_n, dim), dtype=np.float32)
        q = rng.standard_normal((dim,), dtype=np.float32)
        _ = mat @ q  # warmup
        t0 = time.perf_counter()
        for _ in range(10):
            _ = mat @ q
        ms = ((time.perf_counter() - t0) * 1000.0) / 10.0
        vps = int(target_n / max(ms / 1000.0, 1e-6))
        return "numpy-cpu", round(ms, 3), vps
    except Exception:
        pass

    # 3. Pure Python stdlib fallback (sample 250 vectors to stay <50ms, then scale to 2,000)
    sample_n = 250
    q_vec = [math.sin(j * 0.13) for j in range(dim)]
    vecs = [[math.cos((i + j) * 0.07) for j in range(dim)] for i in range(sample_n)]
    t0 = time.perf_counter()
    for v in vecs:
        _ = sum(a * b for a, b in zip(v, q_vec, strict=False))
    elapsed_s = max(time.perf_counter() - t0, 1e-6)
    ms_for_2000 = (elapsed_s * (target_n / sample_n)) * 1000.0
    vps = int(sample_n / elapsed_s)
    return "python-cpu", round(ms_for_2000, 2), vps


def _bench_disk_io(work_dir: Path) -> float:
    """Measure sequential 2 MB write + read speed (MB/s) on the local drive."""
    size_bytes = 2 * 1024 * 1024
    payload = b"V" * size_bytes
    probe = work_dir / "io-probe.bin"
    t0 = time.perf_counter()
    probe.write_bytes(payload)
    _ = probe.read_bytes()
    elapsed = max(time.perf_counter() - t0, 1e-6)
    probe.unlink(missing_ok=True)
    # 2 MB write + 2 MB read = 4 MB total transfer
    return round(4.0 / elapsed, 1)


def select_optimal_librarian_profile(
    hw: HardwareProfile,
    *,
    fts5_index_ms: float,
    fts5_query_ms: float,
    vector_backend: str,
    vector_rank_ms: float,
    vectors_per_sec: int,
    disk_io_mb_s: float,
) -> LibrarianBenchmarkResult:
    """Apply Swiss-clock quality gates to pick the optimal Librarian profile.

    Prefers hardware-accelerated hybrid retrieval by default whenever hardware passes
    benchmarks cleanly; refuses any embedding stack that would degrade latency or quality.
    """
    has_qualifying_nvidia = any(
        g.vendor == "NVIDIA" and (g.vram_mb or 0) >= MIN_GPU_VRAM_MB for g in hw.gpus
    )
    has_apple_mps = any(g.vendor == "Apple" for g in hw.gpus) and hw.ram_total_gb >= MIN_GPU_RAM_GB
    has_gpu_hw = (has_qualifying_nvidia and hw.ram_total_gb >= MIN_GPU_RAM_GB) or has_apple_mps

    disk_ok = disk_io_mb_s >= MIN_DISK_IO_MB_S
    fts_ok = fts5_query_ms <= MAX_FTS5_QUERY_MS
    gpu_measured_ok = (
        vector_rank_ms <= MAX_GPU_RANK_MS
        if vector_backend.startswith("torch-")
        else True  # GPU present on host; torch stack not provisioned yet
    )

    if has_gpu_hw and disk_ok and fts_ok and gpu_measured_ok:
        gpu_label = hw.gpus[0].name if hw.gpus else hw.recommended_librarian_device.upper()
        profile = LibrarianProfile.HYBRID_GPU_FULL
        semantic_ok = True
        vectors_ok = True
        gpu_accel = True
        rationale = (
            f"Hardware-accelerated GPU verified ({gpu_label}, RAM {hw.ram_total_gb:.0f} GB, "
            f"FTS5 {fts5_query_ms:.2f} ms/query, Disk {disk_io_mb_s:.0f} MB/s). "
            "Defaulting to `hybrid-gpu-full` (FTS5 + semantic chunking + dense embeddings + reranking) "
            "for sharpest context precision and lowest token consumption."
        )
    elif (
        hw.ram_total_gb >= MIN_CPU_HYBRID_RAM_GB
        and hw.cpu_physical_cores >= MIN_CPU_HYBRID_CORES
        and disk_ok
        and fts_ok
        and (
            (vector_backend == "numpy-cpu" and vector_rank_ms <= MAX_CPU_NUMPY_RANK_MS)
            or (vector_backend == "python-cpu" and vectors_per_sec >= 8_000)
        )
    ):
        profile = LibrarianProfile.HYBRID_CPU_LIGHT
        semantic_ok = True
        vectors_ok = True
        gpu_accel = False
        rationale = (
            f"Fast CPU host verified ({hw.cpu_physical_cores}C, RAM {hw.ram_total_gb:.0f} GB, "
            f"FTS5 {fts5_query_ms:.2f} ms/query, Disk {disk_io_mb_s:.0f} MB/s, {vector_backend} {vectors_per_sec:,} vec/s). "
            "Defaulting to `hybrid-cpu-light` (FTS5 + AST semantic chunking + lightweight quantized ONNX vectors) "
            "to sharpen retrieval and save tokens without heavy PyTorch overhead."
        )
    else:
        profile = LibrarianProfile.FTS5_SYMBOL_EXACT
        semantic_ok = False
        vectors_ok = False
        gpu_accel = False
        reasons: list[str] = []
        if hw.ram_total_gb < MIN_CPU_HYBRID_RAM_GB:
            reasons.append(f"RAM {hw.ram_total_gb:.1f} GB < {MIN_CPU_HYBRID_RAM_GB:.0f} GB")
        if hw.cpu_physical_cores < MIN_CPU_HYBRID_CORES:
            reasons.append(f"{hw.cpu_physical_cores} physical core(s) < {MIN_CPU_HYBRID_CORES}")
        if not disk_ok:
            reasons.append(f"Disk I/O {disk_io_mb_s:.1f} MB/s < {MIN_DISK_IO_MB_S:.0f} MB/s")
        if not reasons:
            reasons.append(f"vector throughput ({vector_backend}: {vector_rank_ms:.1f} ms / {vectors_per_sec:,} vec/s) below Swiss-clock gate")
        rationale = (
            f"Embedding/vector stack intentionally disabled ({'; '.join(reasons)}) so Vanilla NEVER "
            "degrades responsiveness or agent quality. Using `fts5-symbol-exact` "
            f"(SQLite FTS5 {fts5_query_ms:.2f} ms/query + exact symbol outlines + git co-change)."
        )

    return LibrarianBenchmarkResult(
        measured_at=clock_now()["local_iso"],
        fts5_index_ms=fts5_index_ms,
        fts5_query_ms=fts5_query_ms,
        vector_backend=vector_backend,
        vector_rank_ms=vector_rank_ms,
        vectors_per_sec=vectors_per_sec,
        disk_io_mb_s=disk_io_mb_s,
        recommended_profile=profile,
        semantic_chunking_feasible=semantic_ok,
        dense_vectors_feasible=vectors_ok,
        gpu_accelerated=gpu_accel,
        rationale=rationale,
    )


def run_librarian_benchmark(
    hw: HardwareProfile,
    *,
    work_anchor: Path | None = None,
) -> LibrarianBenchmarkResult:
    """Execute the fast (~0.2–1s) local hardware & Librarian feasibility benchmark."""
    base_dir = work_anchor if (work_anchor and work_anchor.is_dir()) else None
    with tempfile.TemporaryDirectory(prefix="vanilla-bench-", dir=base_dir) as tmp:
        tmp_path = Path(tmp)
        fts5_idx_ms, fts5_q_ms = _bench_fts5(tmp_path)
        vec_backend, vec_rank_ms, vec_vps = _bench_vector_scoring(hw.recommended_librarian_device)
        disk_mb_s = _bench_disk_io(tmp_path)

    return select_optimal_librarian_profile(
        hw,
        fts5_index_ms=fts5_idx_ms,
        fts5_query_ms=fts5_q_ms,
        vector_backend=vec_backend,
        vector_rank_ms=vec_rank_ms,
        vectors_per_sec=vec_vps,
        disk_io_mb_s=disk_mb_s,
    )


def format_benchmark_summary(res: LibrarianBenchmarkResult) -> dict[str, Any]:
    """Return a clean dict for CLI JSON/table display or MCP output."""
    return res.model_dump(mode="json")
