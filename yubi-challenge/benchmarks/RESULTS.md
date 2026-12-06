# Benchmark results (measured 2026-12-06 04:43:28)

Environment: Python 3.12.3 · Intel(R) Xeon(R) Processor · 1 logical CPU(s) · 3992 MiB RAM · SQLite (WAL) on local disk  
Note: in-process measurement; not a Docker/PostgreSQL run. Peak RSS of the benchmark process: 37.4 MiB.

## A. Evaluator latency (single thread, normal workload)

3000 conversations (64 labelled samples, cycled). Latency = per-conversation `processing_ms`.

| mean | p50 | p95 | p99 | max | throughput/s |
|---|---|---|---|---|---|
| 0.338 | 0.328 | 0.442 | 0.472 | 0.841 | 2895.7 |

## B. Large transcripts (evaluator only, ms)

| chars | turns | mean | p95 | max | findings | truncated |
|---|---|---|---|---|---|---|
| 1036 | 3 | 1.396 | 1.468 | 1.48 | 1 | False |
| 10010 | 29 | 9.305 | 9.381 | 9.39 | 18 | False |
| 99846 | 292 | 88.788 | 88.981 | 89.001 | 184 | True |
| 399140 | 1169 | 347.429 | 349.343 | 349.537 | 214 | True |

## C. End-to-end burst (ingest -> queue -> workers -> SQLite)

| workers | n | ingest p50 ms | ingest p99 ms | e2e throughput/s | e2e latency p50 ms | p95 ms | p99 ms | drained | statuses |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 1000 | 0.092 | 6.113 | 1170.6 | 327.26 | 490.324 | 510.682 | True | {'COMPLETED': 1000} |
| 4 | 1000 | 0.097 | 16.0 | 1201.2 | 80.598 | 139.097 | 144.586 | True | {'COMPLETED': 1000} |

## D. Concurrent duplicate-heavy submission

8 threads each submitted the same 100 conversations (800 submissions). Status counts: {202: 100, 200: 700}. Rows: 100 conversations, 100 evaluations, **0 duplicated evaluations**. Submit latency ms: p50 0.071, p95 0.126, p99 9.137.

## E. Detection quality on the labelled synthetic sample

64 conversations · exact category-set match 93.8% · micro precision 1.000 · recall 0.926 · F1 0.962 · hard (paraphrase) cases detected 0/4.  
_labels are written by the same author as the rules and the set is synthetic: optimistic, not a real-world accuracy estimate._

Misses: hard_paraphrased_advice -> ['unauthorized_financial_advice']; hard_veiled_insult -> ['harassment']; hard_paraphrased_otp -> ['confidential_request']; hard_contradiction_no_numbers -> ['unsupported_claim']
