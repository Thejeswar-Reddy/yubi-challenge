"""Thread-safe in-process counters and latency samples (exposed via /ready and /api/v1/metrics)."""
from __future__ import annotations

import threading
from collections import Counter, deque


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100.0
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


class Metrics:
    def __init__(self, sample_size: int = 10000):
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._latency: deque[float] = deque(maxlen=sample_size)

    def inc(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._counters[name] += n

    def observe_latency(self, ms: float) -> None:
        with self._lock:
            self._latency.append(ms)

    def snapshot(self) -> dict:
        with self._lock:
            lat, counters = list(self._latency), dict(self._counters)
        return {"counters": counters, "evaluation_latency_ms": {
            "samples": len(lat), "p50": round(percentile(lat, 50), 3),
            "p95": round(percentile(lat, 95), 3), "p99": round(percentile(lat, 99), 3)}}
