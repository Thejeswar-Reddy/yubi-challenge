# Submission – Problem 4: AI Voice Agent Safety & Invariant Verification

**Candidate Name:** [PLACEHOLDER – Full Name]
**Institution & Roll Identifier:** [PLACEHOLDER – College Name | Roll Number]
**GitHub Repository Link:** [PLACEHOLDER – URL]
**Target Commit Hash:** [PLACEHOLDER – 7-40 char SHA]

## 1. Problem Definition
Continuously audit ~100,000 daily autonomous voice-agent calls (≈1.2/s average) for policy violations, PII leakage, toxicity and unsupported claims. The engineering difficulty is guarantee-grade correctness under duplicates, retries, crashes and concurrency, with explainable, auditable verdicts. Mandatory rules therefore cannot depend on a probabilistic model.

## 2. Solution Approach with Use Case
1. Voice platform POSTs a transcript (single or batch) with an idempotency key; the API returns 202 immediately.
2. A worker evaluates it asynchronously and stores score, status, explained violations, recommended actions.
3. A compliance officer filters the dashboard, drills into flagged calls, exports audit reports.

Trade-offs: deterministic rules/validators *enforce*; lexical retrieval is *advisory* (human review). No ML runtime: fast reproducible build. PostgreSQL via Compose, SQLite fallback. In-process queue behind a `MessageQueue` interface (Kafka/RabbitMQ seam).

## 3. User Interface Design
Streamlit dashboard reading only the API/database: KPIs, safe-vs-flagged, violation/severity/PII/toxicity charts, score distribution, filters (date, agent, type, severity), drill-down (explanations, PII locations, masked transcript, audit trail), CSV/JSON export.

## 4. System Architecture & Technical Approach
Findings F = ⋃ detectors(conversation). Score = clamp₀₋₁₀₀(100 − Σ penalty(severity)·weight(category)·repeat); any mandatory/critical finding forces NON_COMPLIANT and caps the score. All rules, weights and thresholds are YAML, validated at startup; results carry rules-version plus config hash.
- PII: regex candidates + Luhn/Verhoeff/IBAN validators, spoken-digit and unicode-evasion handling (offset-preserving folding), bisect overlap resolution (O(n log n)).
- Policy: forbidden-phrase, mandatory-disclosure, and require-before rules.
- Claims: clause-level TF-IDF inverted-index retrieval with numeric consistency; limitation: no paraphrase/negation understanding.
- State machine PENDING→PROCESSING→COMPLETED|FAILED_RECORDED using atomic conditional UPDATEs, UNIQUE constraints, `ON CONFLICT DO NOTHING`, lease-based crash recovery.

## 5. Invariants, Concurrency & Edge Conditions
`tests/invariants` has one test group per invariant: (1) terminal status for every accepted call, including injected detector failures; (2) duplicates yield one evaluation, enforced by the DB; (3) critical PII masked, raw purged, config rejects unmasked critical types; (4) mandatory violations never COMPLIANT (every mandatory rule triggered, plus noise); (5) 300+ fuzzed malformed payloads, no crash; (6) every violation has rule, method, explanation, valid span; (7) repeated/fresh-engine evaluations share one fingerprint; (8) failures recorded with attempts and audit; stale-lease recovery; (9) 8 threads of contended submissions, no corrupt rows; (10) score in [0,100] (fuzzed, plus DB CHECK).
Adversarial: empty, 400k-char, 5000-turn, unicode/NUL/surrogates, leetspeak, spoken digits, SQL injection, contradictions, prompt injection. Mutation checks confirmed the suite fails if scorer, masking or failure recording breaks.

## 6. Empirical Benchmarks & Performance Metrics
Measured via `scripts/run_benchmarks.py`: Python 3.12.3, 1 vCPU Xeon, 4 GB, in-process, SQLite (WAL), no Docker/PostgreSQL/HTTP; 64 synthetic samples cycled.
- Evaluator, 3,000 calls, single thread: mean 0.338 ms, p50 0.328, p95 0.442, p99 0.472; 2,896/s.
- Large transcripts: 100k chars 89 ms; 399k chars 347 ms.
- Burst of 1,000 through queue+workers+DB: 1,171/s (1 worker), 1,201/s (4 workers); end-to-end latency p50/p95/p99 = 81/139/145 ms (4 workers) vs 327/490/511 ms (1 worker). One core, so throughput barely scales; latency varied between runs.
- 800 contended duplicate submissions: 100 stored, 0 duplicated evaluations.
- Labelled synthetic set: precision 1.00, recall 0.926, F1 0.962; paraphrased "hard" cases 0/4. Labels share an author with the rules: optimistic.
Peak RSS 37.4 MiB. Nothing here is a 100,000-call run.

## 7. Trade-Off Analysis & Scalability Limits
Trade-offs: explainability over paraphrase recall; threads over multiprocessing; raw transcript held briefly (purged on completion) rather than encrypted.
At 10×: (1) GIL-bound detection → process-per-core/replicas; (2) PostgreSQL write amplification → batched inserts, partitioned `violations`/`audit_log`; (3) polling sweeper → broker redelivery (Kafka keyed by conversation id); (4) dashboard aggregates → materialised views.

## 8. AI Assistance Audit Log
Tool: Claude (Anthropic) generated the code in a sandbox session; I reviewed it. Issues observed and fixed (each has a regression test):
1. Claim splitter cut "10.5 percent" at the decimal point → false contradictions; digit-dot-digit exemption.
2. Whole compound sentences were checked against one reference passage ("costs 200 rupees and arrives in 7 days" flagged); verification is now clause-level.
3. Email regex lacked a left anchor, O(n²) on long alphanumeric runs (500k letters >25 s), and the PII overlap resolver was O(n²); found by stress inputs; lookbehind plus bisect (≈0.3 s).
4. "Thank you for verifying. Your balance is…" was flagged: prerequisites in the same turn were ignored.
5. Worker shutdown blocked 10 s with no consumers (suite 43 s → 3.6 s).
6. NUL in `agent_id` would crash PostgreSQL inserts (found in review); sanitised.
The sandbox lacked pytest; tests were run through a compatibility shim, and real pytest is pending.
