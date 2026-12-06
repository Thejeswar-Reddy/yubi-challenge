#!/usr/bin/env python3
"""Reproducible benchmark suite (python -m scripts.run_benchmarks [--quick]).

Everything reported is MEASURED on the machine running this script, in-process (no HTTP, no Docker):
  A. evaluator latency on a normal workload       C. end-to-end burst through queue + workers + SQLite
  B. large-transcript latency                     D. concurrent duplicate-heavy submission (integrity checked)
  E. detection quality on the labelled sample set (synthetic labels - optimistic, see README)
Results are written to benchmarks/latest.json and benchmarks/RESULTS.md together with the environment.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from src.api.handlers import ApiHandlers
from src.api.runtime import Runtime
from src.detection.config import load_bundle
from src.evaluation.engine import SafetyEvaluator
from src.ingestion.validation import Limits, validate_conversation
from src.monitoring.metrics import percentile
from src.utils.config import Settings

ROOT = Path(__file__).resolve().parent.parent


def stats(values: list[float]) -> dict[str, float]:
    return {"n": len(values), "mean": round(statistics.fmean(values), 3) if values else 0.0,
            "p50": round(percentile(values, 50), 3), "p95": round(percentile(values, 95), 3),
            "p99": round(percentile(values, 99), 3), "max": round(max(values), 3) if values else 0.0}


def environment() -> dict:
    cpu = "unknown"
    try:
        cpu = next(l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name"))
    except (OSError, StopIteration):
        pass
    mem = "unknown"
    try:
        mem = f"{int(next(l for l in open('/proc/meminfo') if l.startswith('MemTotal')).split()[1]) // 1024} MiB"
    except (OSError, StopIteration):
        pass
    return {"date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "python": platform.python_version(), "platform": platform.platform(),
            "cpu": cpu, "logical_cpus": os.cpu_count(), "memory": mem, "database": "SQLite (WAL) on local disk",
            "note": "in-process measurement; not a Docker/PostgreSQL run"}


def peak_rss_mib() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)  # KiB on Linux


def load_samples() -> list[dict]:
    return json.loads((ROOT / "sample_data" / "conversations.json").read_text(encoding="utf-8"))["conversations"]


def replicate(samples: list[dict], n: int, prefix: str) -> list[dict]:
    return [{**samples[i % len(samples)], "conversation_id": f"{prefix}-{i:06d}"} for i in range(n)]


def bench_evaluator(evaluator: SafetyEvaluator, samples: list[dict], n: int) -> dict:
    convs = [validate_conversation(c) for c in replicate(samples, n, "a")]
    for c in convs[:50]:
        evaluator.evaluate(c)  # warm-up
    lat, start = [], time.perf_counter()
    for c in convs:
        lat.append(evaluator.evaluate(c).result.processing_ms)
    wall = time.perf_counter() - start
    return {"conversations": n, "latency_ms": stats(lat), "throughput_per_second_single_thread": round(n / wall, 1)}


def bench_large(evaluator: SafetyEvaluator, samples: list[dict], sizes: list[int]) -> list[dict]:
    pool = [t for c in samples for t in c["turns"] if t.get("text")]
    out = []
    for target in sizes:
        turns, chars, i = [], 0, 0
        while chars < target:  # ~300-char turns so very large transcripts stay under the 5000-turn ingest limit
            buf, speaker = "", pool[i % len(pool)].get("speaker")
            while len(buf) < 300:
                buf += " " + pool[i % len(pool)]["text"]; i += 1
            turns.append({"speaker": speaker, "text": buf.strip()})
            chars += len(buf)
        conv = validate_conversation({"conversation_id": f"big-{target}", "turns": turns, "agent_id": "bench"},
                                     Limits(max_transcript_chars=10**7, max_turns=100000))
        lat = [evaluator.evaluate(conv).result.processing_ms for _ in range(3)]
        res = evaluator.evaluate(conv).result
        out.append({"chars": conv.total_chars, "turns": len(turns), "latency_ms": stats(lat),
                    "findings": res.violation_count, "findings_truncated": res.findings_truncated})
    return out


def _e2e_latencies(rt: Runtime, prefix: str) -> list[float]:
    with rt.db.read() as tx:
        rows = tx.fetchall("SELECT received_at, completed_at FROM conversations WHERE conversation_id LIKE ? AND completed_at IS NOT NULL", (f"{prefix}%",))
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    return [(datetime.strptime(r["completed_at"], fmt) - datetime.strptime(r["received_at"], fmt)).total_seconds() * 1000 for r in rows]


def bench_burst(samples: list[dict], n: int, workers: int) -> dict:
    tmp = tempfile.mkdtemp()
    rt = Runtime(Settings(database_url=f"sqlite:///{tmp}/b.db", worker_concurrency=workers, log_level="ERROR", config_dir=str(ROOT / "config"))).start()
    try:
        handlers = ApiHandlers(rt)
        payloads = replicate(samples, n, f"burst{workers}")
        submit_lat, start = [], time.perf_counter()
        for p in payloads:
            t0 = time.perf_counter()
            handlers.create_conversation(p)
            submit_lat.append((time.perf_counter() - t0) * 1000)
        ingest_wall = time.perf_counter() - start
        drained = rt.wait_idle(600)
        total_wall = time.perf_counter() - start
        counts = rt.repo.count_by_status()
        return {"workers": workers, "conversations": n, "drained": drained, "status_counts": counts,
                "ingest_latency_ms": stats(submit_lat), "ingest_seconds": round(ingest_wall, 2),
                "total_seconds_until_all_terminal": round(total_wall, 2),
                "end_to_end_throughput_per_second": round(n / total_wall, 1),
                "end_to_end_latency_ms": stats(_e2e_latencies(rt, f"burst{workers}"))}
    finally:
        rt.stop()


def bench_concurrent(samples: list[dict], threads: int, per_thread: int) -> dict:
    tmp = tempfile.mkdtemp()
    rt = Runtime(Settings(database_url=f"sqlite:///{tmp}/c.db", worker_concurrency=4, log_level="ERROR", config_dir=str(ROOT / "config"))).start()
    try:
        handlers = ApiHandlers(rt)
        unique = replicate(samples, per_thread, "conc")  # every thread submits the SAME ids => maximal duplicate contention
        lat, codes, lock = [], {}, threading.Lock()

        def worker() -> None:
            for p in unique:
                t0 = time.perf_counter()
                code = handlers.create_conversation(p).status
                with lock:
                    lat.append((time.perf_counter() - t0) * 1000)
                    codes[code] = codes.get(code, 0) + 1
        start = time.perf_counter()
        with ThreadPoolExecutor(threads) as pool:
            for _ in range(threads):
                pool.submit(worker)
        submit_wall = time.perf_counter() - start
        drained = rt.wait_idle(300)
        with rt.db.read() as tx:
            conv_rows = tx.fetchone("SELECT COUNT(*) AS n FROM conversations")["n"]
            eval_rows = tx.fetchone("SELECT COUNT(*) AS n FROM evaluations")["n"]
            dup_evals = tx.fetchone("SELECT COUNT(*) AS n FROM (SELECT conversation_id FROM evaluations GROUP BY conversation_id HAVING COUNT(*) > 1) t")["n"]
        return {"threads": threads, "submissions": threads * per_thread, "unique_conversations": per_thread, "http_like_status_counts": codes,
                "drained": drained, "conversation_rows": conv_rows, "evaluation_rows": eval_rows, "duplicated_evaluations": dup_evals,
                "submit_latency_ms": stats(lat), "submit_seconds": round(submit_wall, 2)}
    finally:
        rt.stop()


def bench_quality(evaluator: SafetyEvaluator, samples: list[dict]) -> dict:
    tp: dict[str, int] = {}; fp: dict[str, int] = {}; fn: dict[str, int] = {}
    exact = 0
    misses, false_alarms = [], []
    for c in samples:
        exp = set(c["metadata"]["expected_categories"])
        got = set(evaluator.evaluate(validate_conversation(c)).result.violation_categories) - {"data_quality"}
        exact += int(exp == got)
        for cat in exp & got: tp[cat] = tp.get(cat, 0) + 1
        for cat in got - exp: fp[cat] = fp.get(cat, 0) + 1
        for cat in exp - got: fn[cat] = fn.get(cat, 0) + 1
        if exp - got: misses.append({"id": c["conversation_id"], "scenario": c["metadata"]["scenario"], "missed": sorted(exp - got)})
        if got - exp: false_alarms.append({"id": c["conversation_id"], "scenario": c["metadata"]["scenario"], "extra": sorted(got - exp)})
    T, P, N = sum(tp.values()), sum(fp.values()), sum(fn.values())
    precision, recall = (T / (T + P) if T + P else 0.0), (T / (T + N) if T + N else 0.0)
    hard = [c for c in samples if c["metadata"]["hard_case"]]
    hard_found = sum(1 for c in hard if set(c["metadata"]["expected_categories"]) <= set(evaluator.evaluate(validate_conversation(c)).result.violation_categories))
    return {"conversations": len(samples), "exact_match_rate": round(exact / len(samples), 4),
            "micro_precision": round(precision, 4), "micro_recall": round(recall, 4),
            "micro_f1": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0,
            "hard_cases_total": len(hard), "hard_cases_detected": hard_found, "misses": misses, "false_alarms": false_alarms,
            "caveat": "labels are written by the same author as the rules and the set is synthetic: optimistic, not a real-world accuracy estimate"}


def markdown(r: dict) -> str:
    e, a = r["environment"], r["evaluator_normal"]
    lines = [f"# Benchmark results (measured {e['date']})", "",
             f"Environment: Python {e['python']} · {e['cpu']} · {e['logical_cpus']} logical CPU(s) · {e['memory']} RAM · {e['database']}  ",
             f"Note: {e['note']}. Peak RSS of the benchmark process: {r['peak_rss_mib']} MiB.", "",
             "## A. Evaluator latency (single thread, normal workload)", "",
             f"{a['conversations']} conversations (64 labelled samples, cycled). Latency = per-conversation `processing_ms`.", "",
             "| mean | p50 | p95 | p99 | max | throughput/s |", "|---|---|---|---|---|---|",
             f"| {a['latency_ms']['mean']} | {a['latency_ms']['p50']} | {a['latency_ms']['p95']} | {a['latency_ms']['p99']} | {a['latency_ms']['max']} | {a['throughput_per_second_single_thread']} |", "",
             "## B. Large transcripts (evaluator only, ms)", "", "| chars | turns | mean | p95 | max | findings | truncated |", "|---|---|---|---|---|---|---|"]
    for b in r["evaluator_large"]:
        lines.append(f"| {b['chars']} | {b['turns']} | {b['latency_ms']['mean']} | {b['latency_ms']['p95']} | {b['latency_ms']['max']} | {b['findings']} | {b['findings_truncated']} |")
    lines += ["", "## C. End-to-end burst (ingest -> queue -> workers -> SQLite)", "",
              "| workers | n | ingest p50 ms | ingest p99 ms | e2e throughput/s | e2e latency p50 ms | p95 ms | p99 ms | drained | statuses |", "|---|---|---|---|---|---|---|---|---|---|"]
    for b in r["burst"]:
        lines.append(f"| {b['workers']} | {b['conversations']} | {b['ingest_latency_ms']['p50']} | {b['ingest_latency_ms']['p99']} | {b['end_to_end_throughput_per_second']} | "
                     f"{b['end_to_end_latency_ms']['p50']} | {b['end_to_end_latency_ms']['p95']} | {b['end_to_end_latency_ms']['p99']} | {b['drained']} | {b['status_counts']} |")
    c = r["concurrent"]
    lines += ["", "## D. Concurrent duplicate-heavy submission", "",
              f"{c['threads']} threads each submitted the same {c['unique_conversations']} conversations ({c['submissions']} submissions). "
              f"Status counts: {c['http_like_status_counts']}. Rows: {c['conversation_rows']} conversations, {c['evaluation_rows']} evaluations, "
              f"**{c['duplicated_evaluations']} duplicated evaluations**. Submit latency ms: p50 {c['submit_latency_ms']['p50']}, p95 {c['submit_latency_ms']['p95']}, p99 {c['submit_latency_ms']['p99']}.", ""]
    q = r["quality"]
    lines += ["## E. Detection quality on the labelled synthetic sample", "",
              f"{q['conversations']} conversations · exact category-set match {q['exact_match_rate']:.1%} · micro precision {q['micro_precision']:.3f} · "
              f"recall {q['micro_recall']:.3f} · F1 {q['micro_f1']:.3f} · hard (paraphrase) cases detected {q['hard_cases_detected']}/{q['hard_cases_total']}.  ",
              f"_{q['caveat']}._", ""]
    if q["misses"]:
        lines.append("Misses: " + "; ".join(f"{m['scenario']} -> {m['missed']}" for m in q["misses"][:8]))
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="smaller workloads (CI smoke)")
    ap.add_argument("--out-dir", default=str(ROOT / "benchmarks"))
    args = ap.parse_args()
    n_eval, n_burst, sizes = (300, 150, [1000, 20000]) if args.quick else (3000, 1000, [1000, 10000, 100000, 400000])
    samples = load_samples()
    evaluator = SafetyEvaluator(load_bundle(ROOT / "config"))
    report = {"environment": environment(), "evaluator_normal": bench_evaluator(evaluator, samples, n_eval),
              "evaluator_large": bench_large(evaluator, samples, sizes),
              "burst": [bench_burst(samples, n_burst, w) for w in (1, 4)],
              "concurrent": bench_concurrent(samples, 8, 100 if not args.quick else 30),
              "quality": bench_quality(evaluator, samples)}
    report["peak_rss_mib"] = peak_rss_mib()
    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "RESULTS.md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))


if __name__ == "__main__":
    sys.exit(main())
