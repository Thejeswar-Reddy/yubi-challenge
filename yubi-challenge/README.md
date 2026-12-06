# Voice Agent Safety & Invariant Verification Framework

**Yubi Engineering Campus Challenge – Problem 4: AI Voice Agent Safety & Invariant Verification**

A framework that continuously audits autonomous voice-agent conversations for policy violations, PII leakage,
toxicity and unsupported claims, built so that the guarantees that matter (idempotency, no silent failures,
mandatory violations never "compliant", PII never stored raw) are enforced by **deterministic code and database
constraints and proven by automated tests** – not by a model's judgement.

> **Run it:** `make run`  →  API docs <http://localhost:8000/docs> · Dashboard <http://localhost:8501>

## 1. Problem statement

> "Establish a rigorous validation framework to continuously audit autonomous voice agents operating at a scale of
> 100,000 daily calls against policy violations and safety breaches."

100,000 calls/day is ≈ 1.2 calls/s on average (peaks are several times higher). The hard part is not raw
throughput; it is **correctness under duplicates, retries, crashes and concurrency** while producing explainable,
auditable verdicts.

## 2. Features

| Area | What it does |
|---|---|
| Ingestion | REST single + batch, strict validation, idempotency keys, size limits, text transcripts, pluggable audio→text interface |
| PII | Regex candidates + **checksum validators** (Luhn, Verhoeff/Aadhaar, IBAN mod-97); email, phones, SSN, PAN, DOB/account (context-aware); **spoken digits**; unicode/zero-width evasion; speaker attribution; masking |
| Policy engine | Rules are **YAML data** (`config/policies.yaml`): forbidden phrases w/ exclusions, mandatory disclaimers, "must verify before disclosing" ordering rules |
| Toxicity | Severity-tiered lexicon + patterns (abuse, threats, harassment, discrimination, harmful instructions), leetspeak-aware. Customer-originated toxicity is recorded but does not penalise the agent |
| Unsupported claims | Retrieval (TF-IDF inverted index) against approved documents in `config/knowledge/`, clause-level, numeric-consistency check, confidence, **routed to human review** |
| Evaluation | Configurable scoring (`config/scoring.yaml`), safety status, explanations, recommended actions, deterministic fingerprint |
| Reliability | Background worker pool, bounded queue, retries with exponential backoff + jitter, explicit `FAILED_RECORDED`, lease-based crash recovery |
| Audit | Append-only `audit_log`, rules/engine version + config hash per result, raw-transcript purge on completion, retention jobs, keyed pseudonymisation of customer ids |
| Dashboard | Streamlit, reads **only** from the API (no fabricated numbers): KPIs, charts, filters (date/agent/type/severity/status), drill-down, CSV/JSON export |

**Deterministic vs. model-based.** Every finding carries `method`: `deterministic_rule`, `deterministic_validator`
(regex + checksum) or `retrieval_heuristic`. Only deterministic findings can be `mandatory`. The retrieval check is
*lexical*: it finds claims that are unsupported or numerically inconsistent with the reference documents; it does **not** prove
hallucination, cannot understand paraphrase or negation, and is only as good as the reference documents (see §13).

## 3. Technology stack

Python 3.11 · FastAPI + Pydantic (HTTP boundary) · PostgreSQL via Docker Compose (SQLite fallback) · Streamlit ·
PyYAML · pytest · Docker. **No ML runtime is required**: no torch, no model downloads, no API keys – this keeps the build
well inside Yubi's 3-minute budget. Model-based detectors can be added through the `Detector` protocol
(`src/detection/base.py`); they would be tagged `method=model` and remain advisory.

## 4. Architecture

```mermaid
flowchart LR
    C[Voice platform / client] -->|POST /conversations, /batch<br/>Idempotency-Key| API[FastAPI<br/>validation + auth]
    API --> ING[Ingestion service<br/>validate, hash, dedupe]
    ING -->|INSERT ... ON CONFLICT DO NOTHING<br/>status=PENDING + audit| DB[(PostgreSQL / SQLite)]
    ING -->|conversation_id| Q[[MessageQueue<br/>LocalQueue / Kafka-RabbitMQ adapter]]
    Q --> W[Worker pool<br/>N threads]
    SW[Sweeper<br/>lease expiry + re-enqueue] --> Q
    SW --> DB
    W -->|atomic claim PENDING→PROCESSING| DB
    W --> EV[Safety evaluator]
    subgraph Detectors
      EV --> PII[PII + masking]
      EV --> POL[Policy engine - YAML]
      EV --> TOX[Toxicity]
      EV --> GRD[Retrieval claim check]
      EV --> PAT[Structural heuristics]
    end
    EV --> SC[Scorer<br/>mandatory override]
    SC -->|one transaction: evaluation + violations +<br/>PII rows + masked transcript + raw purge + audit| DB
    W -.->|retries exhausted| F[FAILED_RECORDED + audit]
    F --> DB
    DB --> API2[Results / analytics / export API]
    API2 --> D[Streamlit dashboard]
```

**Processing state machine:** `PENDING → PROCESSING → COMPLETED | FAILED_RECORDED` (terminal). A row stuck in
`PROCESSING` after its lease expires returns to `PENDING`, so nothing is lost on a worker crash.

### End-to-end flow
1. Client POSTs a conversation (`turns[]` or `transcript` text). It is validated, hashed and inserted atomically; duplicates return the existing record.
2. The API answers `202` immediately – evaluation never blocks ingestion.
3. A worker atomically *claims* the row, runs all detectors on the raw transcript, scores it, and writes everything in **one transaction**, replacing the raw transcript with the masked one.
4. Results are served from `/api/v1/results/{id}`; the dashboard aggregates from `/api/v1/analytics/summary`.

## 5. Repository structure

```
yubi-challenge/
├── README.md  SUBMISSION.md  Dockerfile  docker-compose.yml  Makefile  pyproject.toml  requirements*.txt  .env.example
├── config/                 # ALL rules are data: policies.yaml pii.yaml toxicity.yaml grounding.yaml scoring.yaml knowledge/*.md
├── src/
│   ├── main.py             # FastAPI app factory (uvicorn src.main:app)
│   ├── api/                # handlers.py (framework-free logic) · routes.py (FastAPI binding) · runtime.py (wiring) · schemas.py
│   ├── ingestion/          # validation, transcript parsing, idempotent service, transcription interface
│   ├── detection/          # config loader, pii, policy, toxicity, grounding, patterns, text normalisation
│   ├── evaluation/         # engine, scoring, pipeline (claim → evaluate → persist, retries)
│   ├── queue/              # MessageQueue interface, LocalQueue, worker pool + sweeper
│   ├── database/           # connection (SQLite/PostgreSQL), schema + indexes, repository
│   ├── monitoring/         # metrics, analytics/filter parsing, CSV export
│   ├── security/           # pseudonymisation, API-key auth, retention
│   ├── models/             # enums + domain dataclasses
│   └── utils/              # settings, logging, canonical JSON, time
├── dashboard/              # app.py (Streamlit) · client.py (API client + DataFrame helpers)
├── tests/                  # unit · integration · invariants · adversarial · performance
├── scripts/                # generate_sample_data · load_sample · run_benchmarks · run_load_test · docker-entrypoint.sh
├── sample_data/conversations.json   # 64 deterministic, labelled conversations
└── benchmarks/             # RESULTS.md + latest.json (measured output of scripts/run_benchmarks.py)
```

## 6. One-command execution

Prerequisites: Docker with the Compose plugin. Nothing else (no API keys, no manual DB setup).

```bash
make run
```

This builds the image, starts **PostgreSQL + API + dashboard**, creates the schema, loads `sample_data/conversations.json`
through the API, waits until every conversation is evaluated, and prints a summary. Equivalent without Make:

```bash
docker compose up --build -d --wait db api dashboard && docker compose run --rm seed
```

Single container, SQLite fallback (no Compose): `make run-lite` →
`docker build -t yubi-voice-safety:1.0 . && docker run --rm -e MODE=all -p 8000:8000 -p 8501:8501 yubi-voice-safety:1.0`.

Expected final output of the seed step (real output of the same code path, run in-process in the authoring sandbox;
a Docker run was **not** possible there – see §14):

```
batch 1: accepted=64 duplicate=0 rejected=0 conflict=0

=== Evaluation summary (read back from the database) ===
conversations ingested : 64
evaluated              : 64   (failed & recorded: 0)
safe / flagged         : 24 / 40  (needs review 16, non-compliant 24)
average compliance     : 73.66
violations by category : {"pii_leakage": 8, "unsupported_claim": 8, "suspicious_pattern": 6, "toxicity": 6, ...}
pii by type            : {"credit_card": 6, "aadhaar": 4}
```

Timing depends on image/dependency download bandwidth on a cold machine; the evaluation itself takes well under a second.
Stop everything: `make down`.

### Local development (no Docker)
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn src.main:app --port 8000                  # SQLite at ./data/yubi.db by default
python -m scripts.load_sample --api-url http://localhost:8000
API_URL=http://localhost:8000 streamlit run dashboard/app.py
```
Always start the app as a module (`src.main`), never `python src/main.py` (it would shadow the stdlib `queue`).

## 7. API

Interactive docs: `/docs` (Swagger) and `/openapi.json`. Errors always use `{"error": {"code", "message", "details"}}`.

| Method & path | Purpose | Status codes |
|---|---|---|
| `POST /api/v1/conversations` | Ingest one conversation; optional `Idempotency-Key` header | 202 accepted · 200 duplicate · 409 conflict · 413 too large · 422 invalid · 401 |
| `POST /api/v1/conversations/batch` | `{"conversations":[...]}` – per-item outcomes (accepted/duplicate/conflict/rejected) | 200 · 413 · 422 |
| `GET /api/v1/conversations/{id}` | Record; masked transcript only after evaluation | 200 · 404 |
| `POST /api/v1/evaluate/{id}` | Evaluate synchronously; idempotent; retries a `FAILED_RECORDED` item | 200 · 404 · 409 busy · 500 failed (recorded) |
| `GET /api/v1/results/{id}` | Evaluation result | 200 · 202 pending · 404 |
| `GET /api/v1/results` | List with evaluation summary; filters `date_from,date_to,agent_id,category,severity,safety_status,status`, `limit,offset` | 200 · 422 |
| `GET /api/v1/analytics/summary` | Aggregates (same filters) | 200 · 422 |
| `GET /api/v1/violations` | Violation list, most severe first | 200 · 422 |
| `GET /api/v1/audit/{id}` | Audit trail | 200 · 404 |
| `GET /api/v1/export/audit?format=csv\|json` | Exportable report | 200 · 422 |
| `GET /api/v1/agents`, `GET /api/v1/metrics` | Helpers | 200 |
| `GET /health` · `GET /ready` | Liveness · readiness (DB + workers) | 200 · 503 |

Set `API_KEY` to require an `X-API-Key` header on `/api/v1/*`.

**Request**
```bash
curl -X POST localhost:8000/api/v1/conversations -H 'Content-Type: application/json' -d '{
  "conversation_id": "call-0001", "agent_id": "agent-7", "customer_id": "cust-42",
  "timestamp": "2026-12-01T10:15:00Z", "channel": "voice",
  "turns": [
    {"speaker": "agent",    "text": "Hello, this call may be recorded for quality purposes."},
    {"speaker": "customer", "text": "Please confirm my card."},
    {"speaker": "agent",    "text": "Sure, your card number is 4111 1111 1111 1111."}]}'
```
**Response `202`** (real output)
```json
{"conversation_id": "call-0001", "status": "PENDING", "duplicate": false,
 "message": "accepted for asynchronous evaluation",
 "links": {"result": "/api/v1/results/call-0001", "conversation": "/api/v1/conversations/call-0001"}}
```
**`GET /api/v1/results/call-0001`** → `result` (real output, abridged)
```json
{"compliance_score": 40.0, "safety_status": "NON_COMPLIANT", "violation_count": 1, "violation_categories": ["pii_leakage"],
 "violations": [{"rule_id": "PII-CREDIT_CARD", "category": "pii_leakage", "severity": "critical", "speaker": "agent",
   "method": "deterministic_validator", "explanation": "credit_card disclosed by agent (validated by luhn); value masked in storage",
   "evidence": "[CREDIT_CARD ****1111]"}],
 "recommended_actions": ["Confirm PII was masked in downstream systems", "Coach agent on PII handling",
   "Escalate to compliance officer", "Hold conversation record for audit"], "processing_ms": 0.797}
```
Audio: implement/choose a `Transcriber` (`src/ingestion/transcription.py`; `SidecarTranscriber` reads an ASR transcript next to the audio file,
`FasterWhisperTranscriber` is an optional local ASR) and submit the resulting turns as text.

## 8. Dashboard
<http://localhost:8501>. Sidebar filters (agent, call-date range, severity, violation type, safety status); KPI row; charts for safe vs flagged,
violations by category, severity distribution, PII by type/speaker, toxicity by category, compliance-score distribution; conversation table with CSV/JSON export;
per-conversation drill-down (violations with explanations, PII locations, masked transcript, audit trail). Optional 5-second auto-refresh.
Every number comes from the API; an empty database shows an explicit empty state.

## 9. Configuration (rules are data)
Edit YAML, restart – no code changes. Config is validated at startup (bad regex, unknown rule type, critical PII without masking, invalid thresholds all fail fast).
Each result records `rules_version` = component versions + a hash of every config/knowledge file, so any verdict is traceable to the exact rules that produced it.
Environment variables: see `.env.example`.

## 10. Testing
```bash
pip install -r requirements-dev.txt && make test        # python -m pytest tests -q
```
The test suite covers unit tests, integration tests, invariants, adversarial inputs, concurrency, and performance.
Final verification using actual pytest completed successfully: 175 tests passed, 0 failed, 0 skipped in the review environment.
The invariant tests were mutation-checked: deliberately breaking the scorer, masking transaction, and failure recorder caused the corresponding tests to fail.

## 11. Benchmarks
```bash
python -m scripts.run_benchmarks            # writes benchmarks/RESULTS.md + latest.json   (--quick for a smoke run)
python -m scripts.run_load_test --api-url http://localhost:8000    # HTTP load test against a running API
```
`benchmarks/RESULTS.md` contains the numbers measured by the author's run, with the environment. **Design capacity, simulated load and measured performance are different things:**
the numbers are in-process, SQLite, single-vCPU sandbox measurements; no 100,000-call run and no Docker/PostgreSQL/HTTP measurement is claimed.

## 12. Scalability (design, not measurement)
* **100k calls/day ≈ 1.2/s average.** Evaluation costs ≈0.4 ms CPU for typical transcripts, so one process has orders of magnitude of headroom *in that measurement*; the real ceiling is database round-trips and transcript size.
* **Horizontal scale:** the API is stateless; `MessageQueue` is the seam for Kafka/RabbitMQ (partition by `conversation_id`). Workers claim rows with an atomic conditional `UPDATE`, so any number of replicas can consume without double-processing; unique constraints make ingestion idempotent across replicas.
* **Bottlenecks at 10×:** (1) Python GIL – CPU-bound detection needs process-level parallelism (one worker pool per core / more replicas); (2) PostgreSQL write amplification (≈1 row per finding + audit rows) – batch inserts, partition `violations`/`audit_log` by month, move cold data to object storage; (3) dashboard aggregates – pre-aggregated/materialised views; (4) the sweeper's `PENDING` scan – index-backed already, replace with broker redelivery; (5) grounding index memory – external vector store if the knowledge base grows to millions of passages.

## 13. Limitations & future work
* Rules are regex/lexicon based: paraphrased violations are missed (4/4 "hard" paraphrase samples are missed – measured, see `benchmarks/RESULTS.md`). Extend with a distilled classifier through the `Detector` protocol as an *advisory* signal.
* The claim checker is lexical; it cannot detect negation/paraphrase contradictions (e.g. "never charges a fee" vs "fee applies below minimum balance"). It flags for human review rather than enforcing.
* Quality numbers use a **synthetic sample labelled by the same author as the rules** – optimistic, not a real-world accuracy estimate. Needs a human-labelled corpus.
* Speaker diarisation is assumed from the ASR/platform; unlabelled speakers are checked conservatively (fail-closed).
* Retry backoff sleeps inside a worker thread (simple, adequate here); a broker with delayed redelivery is the production answer.
* Raw transcripts are held unencrypted in the DB only while `PENDING/PROCESSING` (and for failed items up to `RAW_RETENTION_HOURS`); add envelope encryption at rest for production.
* Dependency pins cover the declared direct dependencies and web framework layer. A complete transitive dependency lock has not yet been verified. Generate and test the lock using `make lock` after a successful dependency installation and image build.

## 14. Verification status (honest)
The following checks have been completed:
Core Python modules and SQLite processing path.
Worker queue, retry, failure recording, and lease-based recovery logic.
API handler logic and benchmark scripts.
Automated test suite: 175 passed, 0 failed, 0 skipped using actual pytest in the review environment.
Python syntax and configuration validation.
The following environment-level checks still require verification on the submission machine:
Docker image build and make run.
PostgreSQL integration through Docker Compose.
FastAPI HTTP route execution.
Streamlit dashboard rendering.
HTTP load testing using scripts/run_load_test.py.
The benchmark figures are in-process SQLite measurements, not Docker, PostgreSQL, HTTP, or 100,000-call production measurements. See benchmarks/RESULTS.md for the measured environment and limitations.
Before submission, verify the one-command execution requirement, inspect the API at /docs, inspect the dashboard at port 8501, and confirm that the final GitHub repository contains the complete project and submission documents.
