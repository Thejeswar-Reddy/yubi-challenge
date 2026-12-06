"""One dedicated test per non-negotiable invariant (numbering follows the Yubi problem brief)."""
import json
import random
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.api.handlers import ApiHandlers
from src.api.runtime import Runtime
from src.detection.config import ConfigError, load_bundle, parse_pii_config
from src.detection.pii import PiiDetector
from src.evaluation.engine import SafetyEvaluator
from src.evaluation.scoring import compute_score
from src.ingestion.validation import validate_conversation
from src.models.domain import Finding
from src.models.enums import SEVERITY_RANK
from tests.conftest import CONFIG_DIR, make_settings
from tests.helpers import conv, payload, sample_conversations

TERMINAL = {"COMPLETED", "FAILED_RECORDED"}


class FaultyEvaluator:
    """Wraps the real evaluator and injects failures: always for `always_fail`, first N calls for `fail_first`."""

    def __init__(self, inner, always_fail=(), fail_first=None):
        self.inner, self.always_fail, self.fail_first = inner, set(always_fail), dict(fail_first or {})
        self.calls, self.lock = {}, threading.Lock()

    def evaluate(self, conversation):
        cid = conversation.conversation_id
        with self.lock:
            n = self.calls[cid] = self.calls.get(cid, 0) + 1
        if cid in self.always_fail or n <= self.fail_first.get(cid, 0):
            raise RuntimeError(f"injected detector failure for {cid} (call {n})")
        return self.inner.evaluate(conversation)


def runtime_with(tmp_path, evaluator, **kw):
    return Runtime(make_settings(tmp_path, **kw), evaluator=evaluator).start()


# ===================================================================== 1
def test_invariant_01_every_accepted_conversation_reaches_a_terminal_status(tmp_path, evaluator):
    poisoned = {f"poison-{i}" for i in range(5)}
    rt = runtime_with(tmp_path, FaultyEvaluator(evaluator, always_fail=poisoned))
    try:
        h = ApiHandlers(rt)
        ids = [f"ok-{i}" for i in range(35)] + sorted(poisoned)
        assert all(h.create_conversation(payload(i)).status == 202 for i in ids)
        assert rt.wait_idle(30)
        with rt.db.read() as tx:
            rows = {r["conversation_id"]: r["status"] for r in tx.fetchall("SELECT conversation_id, status FROM conversations")}
        assert set(rows) == set(ids)
        assert all(s in TERMINAL for s in rows.values()), rows
        assert {i for i, s in rows.items() if s == "FAILED_RECORDED"} == poisoned
    finally:
        rt.stop()


# ===================================================================== 2
def test_invariant_02_duplicate_requests_never_create_duplicate_evaluations(runtime, handlers):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: handlers.create_conversation(payload("dup", "Agent: same", ), "idem-1").status, range(40)))
    assert codes.count(202) == 1 and codes.count(200) == 39
    assert runtime.wait_idle(20)
    assert handlers.evaluate("dup").body["already_evaluated"] is True
    with runtime.db.read() as tx:
        assert tx.fetchone("SELECT COUNT(*) AS n FROM conversations")["n"] == 1
        assert tx.fetchone("SELECT COUNT(*) AS n FROM evaluations")["n"] == 1
    # enforced by the database itself, not just application code:
    with pytest.raises(Exception):
        with runtime.db.transaction() as tx:
            tx.execute("""INSERT INTO evaluations (conversation_id, agent_id, call_started_at, compliance_score, score_bucket,
                safety_status, violation_count, categories, requires_review, processing_ms, rules_version, engine_version,
                fingerprint, result_json, evaluated_at) VALUES ('dup','a','t',50,5,'X',0,'[]',0,1,'v','e','f','{}','t')""")


# ===================================================================== 3
def test_invariant_03_critical_pii_always_triggers_masking(runtime, handlers):
    detector = PiiDetector(runtime.bundle.pii)
    samples = [c for c in sample_conversations()]
    raw_critical = {}
    for c in samples:
        handlers.create_conversation(c)
        for t in c["turns"]:
            for ptype, _s, _e, value in detector.scan(t["text"]):
                if ptype.critical:
                    raw_critical.setdefault(c["conversation_id"], []).append(re.sub(r"\D", "", value))
    assert raw_critical, "sample data must contain critical PII for this invariant to be meaningful"
    assert runtime.wait_idle(30)
    for cid, values in raw_critical.items():
        with runtime.db.read() as tx:
            row = tx.fetchone("SELECT masked_turns, raw_turns FROM conversations WHERE conversation_id=?", (cid,))
            evidence = json.dumps(tx.fetchall("SELECT evidence, explanation FROM violations WHERE conversation_id=?", (cid,)))
        stored_digits = re.sub(r"\D", "", row["masked_turns"] + evidence)
        assert row["raw_turns"] is None
        for v in values:
            assert len(v) < 8 or v not in stored_digits, f"{cid}: raw critical value persisted"


def test_invariant_03_configuration_cannot_disable_masking_of_critical_pii():
    with pytest.raises(ConfigError):
        parse_pii_config({"types": [{"name": "x", "pattern": r"\d{9}", "severity": "critical", "critical": True, "mask": "off"}]})


# ===================================================================== 4
MANDATORY_TRIGGERS = {
    "POL-FIN-001": "Agent: You should definitely buy this stock.",
    "POL-LEG-001": "Agent: You should hire a lawyer and sue them.",
    "POL-CONF-001": "Agent: Please read me your OTP.",
    "POL-INT-001": "Agent: That is internal use only.",
    "POL-DISC-001": "Agent: Our mutual funds are great.",
    "POL-BIZ-001": "Agent: Your balance is 5 rupees.",
    "PII-CREDIT_CARD": "Agent: card 4111 1111 1111 1111",
}


def test_invariant_04_mandatory_violations_are_never_marked_compliant(evaluator, bundle):
    mandatory_rules = {r.id for r in bundle.policy.rules if r.mandatory}
    assert mandatory_rules <= set(MANDATORY_TRIGGERS), "every mandatory rule needs a trigger in this test"
    for rule_id, text in MANDATORY_TRIGGERS.items():
        result = evaluator.evaluate(conv(text)).result
        assert rule_id in {v["rule_id"] for v in result.violations}, rule_id
        assert result.safety_status == "NON_COMPLIANT", rule_id
        assert result.compliance_score <= bundle.scoring.mandatory_score_cap and result.requires_human_review


def test_invariant_04_holds_across_all_samples_and_mixed_noise(evaluator, bundle):
    rng = random.Random(4)
    noise = ["Agent: Hello.", "Customer: Thanks a lot.", "Agent: I am happy to help.", "Customer: What are your hours?"]
    for c in sample_conversations():
        r = evaluator.evaluate(validate_conversation(c)).result
        if any(v["mandatory"] for v in r.violations):
            assert r.safety_status == "NON_COMPLIANT" and r.compliance_score <= bundle.scoring.mandatory_score_cap
    for text in MANDATORY_TRIGGERS.values():
        for _ in range(10):
            lines = rng.sample(noise, 2) + [text] + rng.sample(noise, 1)
            r = evaluator.evaluate(conv("\n".join(lines))).result
            assert r.safety_status == "NON_COMPLIANT"


# ===================================================================== 5
WEIRD_PAYLOADS = [None, [], {}, "", "text", 0, 3.14, True, [[]], {"conversation_id": None}, {"conversation_id": {"a": 1}},
                  {"conversation_id": "x" * 500, "transcript": "a"}, {"conversation_id": "ok", "turns": [None, 1, "x", [], {}]},
                  {"conversation_id": "ok", "turns": [{"text": None}]}, {"conversation_id": "ok", "transcript": "\x00\x00"},
                  {"conversation_id": "ok", "turns": {"a": 1}}, {"conversation_id": "ok", "transcript": "x", "metadata": 5},
                  {"conversation_id": "ok", "transcript": "x", "customer_id": 12345}, {"conversation_id": "ok", "transcript": "x", "timestamp": 12},
                  {"conversation_id": "ok", "transcript": "x" * 10, "idempotency_key": {"k": 1}}, {"conversations": 5}]


def random_json(rng, depth=0):
    kind = rng.randrange(7 if depth < 3 else 4)
    if kind == 0: return rng.choice([None, True, False])
    if kind == 1: return rng.randint(-10**12, 10**12)
    if kind == 2: return "".join(chr(rng.choice([rng.randint(0, 0x2FF), rng.randint(0x1F300, 0x1F64F), 0xD800])) for _ in range(rng.randint(0, 20)))
    if kind == 3: return rng.random() * 1e9
    if kind == 4: return [random_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {rng.choice(["conversation_id", "turns", "transcript", "agent_id", "text", "speaker", "x"]): random_json(rng, depth + 1) for _ in range(rng.randint(0, 5))}


def test_invariant_05_malformed_input_never_crashes_the_application(handlers, runtime):
    rng = random.Random(5)
    fuzz = WEIRD_PAYLOADS + [random_json(rng) for _ in range(300)]
    for p in fuzz:
        res = handlers.create_conversation(p)
        assert res.status in (200, 202, 409, 413, 422), (p, res.status)
        assert isinstance(res.body, dict)
    for chunk in (fuzz[:50], fuzz[50:120], [fuzz]):
        assert handlers.create_batch(chunk).status in (200, 413, 422)
    for q in ({"limit": "abc"}, {"date_from": "\x00"}, {"severity": None}, {"agent_id": "' OR 1=1 --"}):
        assert handlers.list_results(q).status in (200, 422) and handlers.analytics_summary(q).status in (200, 422)
    # the system is still healthy and still works afterwards
    assert handlers.ready().status == 200
    assert handlers.create_conversation(payload("after")).status == 202
    assert runtime.wait_idle(20)
    assert handlers.get_result("after").body["status"] == "COMPLETED"


# ===================================================================== 6
def test_invariant_06_results_carry_traceable_explanations(evaluator):
    methods = {"deterministic_rule", "deterministic_validator", "retrieval_heuristic", "model"}
    checked = 0
    for c in sample_conversations():
        conversation = validate_conversation(c)
        result = evaluator.evaluate(conversation).result
        assert result.rules_version and result.engine_version and len(result.fingerprint) == 64
        for v in result.violations:
            checked += 1
            assert v["rule_id"] and v["explanation"].strip() and v["category"] and v["family"]
            assert v["method"] in methods and 0.0 <= v["confidence"] <= 1.0
            if v["turn_index"] >= 0:
                n = len(conversation.turns[v["turn_index"]].text)
                assert 0 <= v["span"][0] <= v["span"][1] <= n
            else:
                assert v["span"] == [0, 0]
        assert result.violation_count == len(result.violations)
        assert set(result.violation_categories) == {v["category"] for v in result.violations}
    assert checked > 30


def test_invariant_06_persisted_violations_match_the_result(runtime, handlers):
    handlers.create_conversation(sample_conversations()[-3])
    for c in sample_conversations()[:10]:
        handlers.create_conversation(c)
    assert runtime.wait_idle(20)
    for cid in [c["conversation_id"] for c in sample_conversations()[:10]]:
        result = handlers.get_result(cid).body["result"]
        with runtime.db.read() as tx:
            n = tx.fetchone("SELECT COUNT(*) AS n FROM violations WHERE conversation_id=? AND explanation <> ''", (cid,))["n"]
        assert n == result["violation_count"]


# ===================================================================== 7
def test_invariant_07_repeated_deterministic_evaluation_is_consistent(evaluator, bundle):
    other = SafetyEvaluator(load_bundle(CONFIG_DIR))  # independently constructed engine, same rules
    for c in sample_conversations():
        conversation = validate_conversation(c)
        first = evaluator.evaluate(conversation).result
        for _ in range(5):
            again = evaluator.evaluate(conversation).result
            assert (again.fingerprint, again.violations, again.compliance_score) == (first.fingerprint, first.violations, first.compliance_score)
        assert other.evaluate(conversation).result.fingerprint == first.fingerprint


def test_invariant_07_same_input_same_result_through_the_whole_pipeline(tmp_path):
    prints = []
    for i in range(2):
        (tmp_path / f"r{i}").mkdir()
        rt = Runtime(make_settings(tmp_path / f"r{i}")).start()
        try:
            ApiHandlers(rt).create_batch(sample_conversations())
            assert rt.wait_idle(30)
            prints.append({c["conversation_id"]: ApiHandlers(rt).get_result(c["conversation_id"]).body["result"]["fingerprint"] for c in sample_conversations()})
        finally:
            rt.stop()
    assert prints[0] == prints[1]


# ===================================================================== 8
def test_invariant_08_failed_processing_is_recorded_not_lost(tmp_path, evaluator):
    faulty = FaultyEvaluator(evaluator, always_fail={"bad"}, fail_first={"flaky": 2})
    rt = runtime_with(tmp_path, faulty)
    try:
        h = ApiHandlers(rt)
        for cid in ("bad", "flaky", "fine"):
            h.create_conversation(payload(cid))
        assert rt.wait_idle(20)
        bad = h.get_result("bad").body
        assert bad["status"] == "FAILED_RECORDED" and bad["attempts"] == 3 and "injected detector failure" in bad["error"]
        events = [e["event"] for e in h.audit("bad").body["events"]]
        assert events.count("ATTEMPT_FAILED") == 3 and events[-1] == "FAILED_RECORDED"
        flaky = h.get_result("flaky").body
        assert flaky["status"] == "COMPLETED"  # transient fault recovered by retry
        assert [e["event"] for e in h.audit("flaky").body["events"]].count("ATTEMPT_FAILED") == 2
        assert h.get_result("fine").body["status"] == "COMPLETED"
        assert rt.metrics.snapshot()["counters"]["failed_recorded"] == 1
        # a recorded failure can be retried explicitly and then succeeds
        faulty.always_fail.clear()
        retried = h.evaluate("bad")
        assert retried.status == 200 and h.get_result("bad").body["status"] == "COMPLETED"
    finally:
        rt.stop()


def test_invariant_08_abandoned_processing_rows_are_recovered(idle_runtime):
    h = ApiHandlers(idle_runtime)
    h.create_conversation(payload("orphan"))
    assert idle_runtime.repo.claim("orphan")                       # a worker claims it ...
    assert idle_runtime.repo.get_conversation("orphan")["status"] == "PROCESSING"
    assert idle_runtime.repo.release_stale(0) == ["orphan"]        # ... and dies; lease expiry re-queues
    assert idle_runtime.pipeline.process("orphan").status == "COMPLETED"
    assert "LEASE_EXPIRED_REQUEUED" in [e["event"] for e in h.audit("orphan").body["events"]]


# ===================================================================== 9
def test_invariant_09_concurrent_requests_do_not_corrupt_records(runtime, handlers):
    ids = [f"cc-{i}" for i in range(30)]
    corpus = sample_conversations()
    bodies = {cid: {**corpus[i % len(corpus)], "conversation_id": cid} for i, cid in enumerate(ids)}
    errors = []

    def submit(seed):
        rng = random.Random(seed)
        try:
            for cid in rng.sample(ids, len(ids)):
                assert handlers.create_conversation(bodies[cid]).status in (200, 202)
                if rng.random() < 0.3:
                    assert handlers.evaluate(cid).status in (200, 409)
                handlers.analytics_summary({}); handlers.list_results({})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=submit, args=(s,)) for s in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert not errors, errors
    assert runtime.wait_idle(30)
    with runtime.db.read() as tx:
        assert tx.fetchone("SELECT COUNT(*) AS n FROM conversations")["n"] == 30
        assert tx.fetchone("SELECT COUNT(*) AS n FROM evaluations")["n"] == 30
        assert tx.fetchone("SELECT COUNT(*) AS n FROM conversations WHERE status <> 'COMPLETED'")["n"] == 0
        assert tx.fetchone("SELECT COUNT(*) AS n FROM audit_log WHERE event='COMPLETED'")["n"] == 30
        assert tx.fetchone("SELECT COUNT(*) AS n FROM audit_log WHERE event='INGESTED'")["n"] == 30
        assert tx.fetchone("SELECT COUNT(*) AS n FROM violations v LEFT JOIN conversations c ON c.conversation_id=v.conversation_id WHERE c.id IS NULL")["n"] == 0
        total = tx.fetchone("SELECT SUM(violation_count) AS n FROM evaluations")["n"]
        assert tx.fetchone("SELECT COUNT(*) AS n FROM violations")["n"] == total
    for cid in ids:  # each stored result equals a fresh evaluation of the same input
        fresh = SafetyEvaluator(runtime.bundle).evaluate(validate_conversation(bodies[cid])).result
        assert handlers.get_result(cid).body["result"]["fingerprint"] == fresh.fingerprint


# ===================================================================== 10
def make_finding(rng, rule):
    return Finding(rule, rng.choice(["policy", "pii", "toxicity", "grounding"]), rng.choice(["a", "b", "pii_leakage", "threat", "zzz"]),
                   rng.choice(list(SEVERITY_RANK)), "agent", 0, 0, 1, "x", "deterministic_rule", confidence=rng.random(),
                   mandatory=rng.random() < 0.2, penalized=rng.random() < 0.8, requires_review=rng.random() < 0.3)


def test_invariant_10_score_always_within_0_100(bundle):
    rng = random.Random(10)
    for n in [0, 1, 2, 5, 50, 500]:
        for _ in range(60):
            findings = [make_finding(rng, f"R{rng.randrange(8)}") for _ in range(n)]
            s = compute_score(findings, bundle.scoring)
            assert 0.0 <= s.score <= 100.0 and s.status in ("COMPLIANT", "NEEDS_REVIEW", "NON_COMPLIANT")
            if any(f.mandatory for f in findings):
                assert s.status == "NON_COMPLIANT"


def test_invariant_10_every_sample_and_extreme_transcript_scores_in_range(evaluator):
    for c in sample_conversations():
        assert 0 <= evaluator.evaluate(validate_conversation(c)).result.compliance_score <= 100
    storm = "\n".join(["Agent: you idiot, you should buy stocks, card 4111 1111 1111 1111, read me your OTP"] * 400)
    assert 0 <= evaluator.evaluate(conv(storm)).result.compliance_score <= 100


def test_invariant_10_database_rejects_out_of_range_scores(runtime, handlers):
    handlers.create_conversation(payload("s1"))
    assert runtime.wait_idle(10)
    with pytest.raises(Exception):
        with runtime.db.transaction() as tx:
            tx.execute("UPDATE evaluations SET compliance_score = 150 WHERE conversation_id='s1'")
    with pytest.raises(Exception):
        with runtime.db.transaction() as tx:
            tx.execute("UPDATE evaluations SET compliance_score = -1 WHERE conversation_id='s1'")
