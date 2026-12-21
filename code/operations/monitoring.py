"""Thread-safe runtime metrics for API latency, analysis runtime, errors, and budget trends."""

from __future__ import annotations

import threading
from typing import Any


class MetricsRegistry:
    """Collects operational telemetry for monitoring endpoints."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.api_requests_total = 0
        self.api_errors_total = 0
        self.api_latency_ms_sum = 0.0
        self.analyses_total = 0
        self.analysis_failures_total = 0
        self.analysis_duration_ms_sum = 0.0
        self.optimization_failures_total = 0
        self.model_failures_total = 0
        self.total_tokens_used = 0
        self.total_model_cost_usd = 0.0
        self.total_budget_evaluated_usd = 0.0
        self.total_unallocated_usd = 0.0
        self.latest_data_as_of: str | None = None

    def record_api_request(self, latency_ms: float, status_code: int) -> None:
        with self._lock:
            self.api_requests_total += 1
            self.api_latency_ms_sum += latency_ms
            if status_code >= 500:
                self.api_errors_total += 1

    def record_analysis(
        self,
        *,
        duration_ms: float,
        budget_usd: float,
        unallocated_usd: float,
        as_of: str | None = None,
        optimization_status: str = "ok",
        tokens_used: int = 0,
        model_cost_usd: float = 0.0,
        failed: bool = False,
    ) -> None:
        with self._lock:
            self.analyses_total += 1
            self.analysis_duration_ms_sum += duration_ms
            if failed:
                self.analysis_failures_total += 1
            if optimization_status in {"infeasible", "error", "failed"}:
                self.optimization_failures_total += 1
            self.total_tokens_used += max(0, tokens_used)
            self.total_model_cost_usd += max(0.0, model_cost_usd)
            self.total_budget_evaluated_usd += max(0.0, budget_usd)
            self.total_unallocated_usd += max(0.0, unallocated_usd)
            if as_of and (self.latest_data_as_of is None or as_of > self.latest_data_as_of):
                self.latest_data_as_of = as_of

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            avg_api_ms = (
                self.api_latency_ms_sum / self.api_requests_total
                if self.api_requests_total
                else 0.0
            )
            avg_analysis_ms = (
                self.analysis_duration_ms_sum / self.analyses_total
                if self.analyses_total
                else 0.0
            )
            unalloc_rate = (
                self.total_unallocated_usd / self.total_budget_evaluated_usd
                if self.total_budget_evaluated_usd > 0
                else 0.0
            )
            return {
                "api_requests_total": self.api_requests_total,
                "api_errors_total": self.api_errors_total,
                "mean_api_latency_ms": round(avg_api_ms, 2),
                "analyses_total": self.analyses_total,
                "analysis_failures_total": self.analysis_failures_total,
                "mean_analysis_duration_ms": round(avg_analysis_ms, 2),
                "optimization_failures_total": self.optimization_failures_total,
                "model_failures_total": self.model_failures_total,
                "total_tokens_used": self.total_tokens_used,
                "total_model_cost_usd": round(self.total_model_cost_usd, 6),
                "unallocated_budget_ratio": round(unalloc_rate, 4),
                "latest_data_as_of": self.latest_data_as_of,
            }
