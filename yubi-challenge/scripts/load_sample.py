#!/usr/bin/env python3
"""Load the sample conversations and run the evaluation pipeline end-to-end, then print a summary.

HTTP mode (used by `make run`):   python -m scripts.load_sample --api-url http://api:8000
Direct mode (no web server):      python -m scripts.load_sample --direct
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def _print_summary(summary: dict, elapsed: float) -> None:
    print("\n=== Evaluation summary (read back from the database) ===")
    print(f"conversations ingested : {summary['total_conversations']}")
    print(f"evaluated              : {summary['evaluated']}   (failed & recorded: {summary['failed_recorded']})")
    print(f"safe / flagged         : {summary['safe']} / {summary['flagged']}  (needs review {summary['needs_review']}, non-compliant {summary['non_compliant']})")
    print(f"average compliance     : {summary['average_score']}")
    print(f"violations by category : {json.dumps(summary['violations_by_category'])}")
    print(f"pii by type            : {json.dumps(summary['pii_by_type'])}")
    print(f"wall time              : {elapsed:.1f}s")


def run_http(api_url: str, data: list[dict], timeout: float) -> int:
    import requests
    base = api_url.rstrip("/")
    start = time.monotonic()
    for _ in range(60):  # wait for API readiness
        try:
            if requests.get(f"{base}/ready", timeout=3).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(1)
    else:
        print("API did not become ready", file=sys.stderr)
        return 1
    for i in range(0, len(data), 500):
        resp = requests.post(f"{base}/api/v1/conversations/batch", json={"conversations": data[i:i + 500]}, timeout=60)
        resp.raise_for_status()
        body = resp.json()
        print(f"batch {i // 500 + 1}: accepted={body['accepted']} duplicate={body['duplicate']} rejected={body['rejected']} conflict={body['conflict']}")
    while time.monotonic() - start < timeout:
        summary = requests.get(f"{base}/api/v1/analytics/summary", timeout=10).json()
        pending = summary["by_processing_status"].get("PENDING", 0) + summary["by_processing_status"].get("PROCESSING", 0)
        if pending == 0:
            _print_summary(summary, time.monotonic() - start)
            return 0
        time.sleep(0.5)
    print("timed out waiting for evaluation to finish", file=sys.stderr)
    return 1


def run_direct(data: list[dict], timeout: float) -> int:
    from src.api.handlers import ApiHandlers
    from src.api.runtime import Runtime
    from src.utils.config import Settings
    start = time.monotonic()
    rt = Runtime(Settings.from_env()).start()
    try:
        body = ApiHandlers(rt).create_batch({"conversations": data}).body
        print(f"batch: accepted={body['accepted']} duplicate={body['duplicate']} rejected={body['rejected']} conflict={body['conflict']}")
        if not rt.wait_idle(timeout):
            print("timed out waiting for evaluation to finish", file=sys.stderr)
            return 1
        from src.database.repository import Filters
        _print_summary(rt.repo.summary(Filters()), time.monotonic() - start)
        return 0
    finally:
        rt.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="sample_data/conversations.json")
    ap.add_argument("--api-url", default="http://localhost:8000")
    ap.add_argument("--direct", action="store_true")
    ap.add_argument("--timeout", type=float, default=150)
    args = ap.parse_args()
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))["conversations"]
    return run_direct(data, args.timeout) if args.direct else run_http(args.api_url, data, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
