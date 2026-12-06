#!/usr/bin/env python3
"""HTTP load test against a RUNNING API (python -m scripts.run_load_test --api-url http://localhost:8000).

Measures ingestion latency (client-side, per request), request throughput and end-to-end time until every
accepted conversation reaches a terminal status. Reports only what it measures; it makes no capacity claims.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-url", default="http://localhost:8000")
    ap.add_argument("--file", default="sample_data/conversations.json")
    ap.add_argument("--requests", type=int, default=500)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--duplicate-ratio", type=float, default=0.1, help="fraction of requests re-sending an earlier id")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--timeout", type=float, default=300)
    args = ap.parse_args()

    base = args.api_url.rstrip("/")
    templates = json.loads(Path(args.file).read_text(encoding="utf-8"))["conversations"]
    run_id = f"lt{int(time.time())}"
    rng = random.Random(1)
    payloads = []
    for i in range(args.requests):
        if payloads and rng.random() < args.duplicate_ratio:
            payloads.append(rng.choice(payloads))  # exact duplicate -> must be idempotent
        else:
            payloads.append({**templates[i % len(templates)], "conversation_id": f"{run_id}-{i:06d}"})
    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    local = threading.local()
    latencies: list[float] = []
    codes: dict[int, int] = {}
    lock = threading.Lock()

    def send(payload: dict) -> None:
        sess = getattr(local, "s", None) or requests.Session()
        local.s = sess
        t0 = time.perf_counter()
        try:
            code = sess.post(f"{base}/api/v1/conversations", json=payload, headers=headers, timeout=30).status_code
        except requests.RequestException:
            code = 0
        dt = (time.perf_counter() - t0) * 1000
        with lock:
            latencies.append(dt)
            codes[code] = codes.get(code, 0) + 1

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(send, payloads))
    ingest_wall = time.perf_counter() - t_start

    unique_ids = sorted({p["conversation_id"] for p in payloads})
    deadline = time.monotonic() + args.timeout
    pending = len(unique_ids)
    while time.monotonic() < deadline:
        rows = requests.get(f"{base}/api/v1/results", params={"limit": 500}, headers=headers, timeout=30).json()["items"]
        pending = sum(1 for r in rows if r["conversation_id"].startswith(run_id) and r["status"] in ("PENDING", "PROCESSING"))
        done = sum(1 for r in rows if r["conversation_id"].startswith(run_id) and r["status"] in ("COMPLETED", "FAILED_RECORDED"))
        if pending == 0 and done >= min(len(unique_ids), 500):
            break
        time.sleep(0.5)
    total_wall = time.perf_counter() - t_start

    report = {
        "api_url": base, "requests": args.requests, "unique_conversations": len(unique_ids), "concurrency": args.concurrency,
        "duplicate_ratio": args.duplicate_ratio, "http_status_counts": codes,
        "ingest_latency_ms": {"mean": round(statistics.fmean(latencies), 2), "p50": round(pct(latencies, 50), 2),
                              "p95": round(pct(latencies, 95), 2), "p99": round(pct(latencies, 99), 2)},
        "ingest_requests_per_second": round(args.requests / ingest_wall, 1),
        "seconds_until_all_terminal": round(total_wall, 2), "still_pending": pending}
    print(json.dumps(report, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
