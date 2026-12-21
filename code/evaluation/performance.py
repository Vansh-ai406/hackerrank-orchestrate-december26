"""Measured runtime and peak memory performance benchmarking."""

from __future__ import annotations

import time
import tracemalloc
from pathlib import Path
from typing import Any

from agent import CampaignAgent, EvidenceStore


def measure_performance(dataset_dir: Path) -> dict[str, Any]:
    """Measure SQLite load time, 500-case planning latency, and peak memory via tracemalloc."""
    tracemalloc.start()
    t_load_start = time.perf_counter()
    store = EvidenceStore(dataset_dir)
    load_ms = (time.perf_counter() - t_load_start) * 1000.0

    agent = CampaignAgent(store, use_model=False)
    per_case_ms: list[float] = []
    t_run_start = time.perf_counter()
    for request in store.requests:
        t0 = time.perf_counter()
        agent.plan(request)
        per_case_ms.append((time.perf_counter() - t0) * 1000.0)
    total_run_ms = (time.perf_counter() - t_run_start) * 1000.0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    sorted_ms = sorted(per_case_ms)
    p95_idx = min(len(sorted_ms) - 1, int(0.95 * len(sorted_ms))) if sorted_ms else 0
    return {
        "dataset_load_ms": round(load_ms, 2),
        "total_requests": len(per_case_ms),
        "total_500_case_runtime_ms": round(total_run_ms, 2),
        "mean_ms_per_request": round(sum(per_case_ms) / max(len(per_case_ms), 1), 3),
        "p95_ms_per_request": round(sorted_ms[p95_idx], 3) if sorted_ms else 0.0,
        "peak_memory_mb": round(peak_bytes / (1024 * 1024), 2),
        "model_api_cost_usd": 0.0,
    }
