"""Integration tests: real SQLite DB + queue + worker threads + handler layer (the logic behind every endpoint)."""
import json
import time

import pytest

from src.api.handlers import ApiHandlers
from src.api.runtime import Runtime
from src.database.repository import Filters
from tests.conftest import make_settings
from tests.helpers import payload, sample_conversations


def finish(rt, timeout=20):
    assert rt.wait_idle(timeout), rt.repo.count_by_status()


CARD_CALL = "Agent: Your card number is 4111 1111 1111 1111.\nCustomer: thanks"


def test_ingest_poll_result_full_flow(handlers, runtime):
    r = handlers.create_conversation(payload("c1", CARD_CALL, customer_id="cust-9"))
    assert r.status == 202 and r.body["status"] == "PENDING" and not r.body["duplicate"]
    finish(runtime)
    res = handlers.get_result("c1")
    assert res.status == 200 and res.body["status"] == "COMPLETED"
    result = res.body["result"]
    assert result["safety_status"] == "NON_COMPLIANT" and "pii_leakage" in result["violation_categories"]
    assert result["recommended_actions"] and result["rules_version"] and result["processing_ms"] >= 0


def test_stored_data_is_protected(runtime, handlers):
    handlers.create_conversation(payload("c1", CARD_CALL, customer_id="cust-9"))
    finish(runtime)
    conv = handlers.get_conversation("c1").body
    text = json.dumps(conv)
    assert "4111 1111 1111 1111" not in text and "****1111" in text
    assert "cust-9" not in text and conv["customer_ref"].startswith("cust_")
    with runtime.db.read() as tx:
        row = tx.fetchone("SELECT raw_turns, masked_turns FROM conversations WHERE conversation_id='c1'")
        dump = json.dumps(tx.fetchall("SELECT evidence, explanation FROM violations"))
    assert row["raw_turns"] is None, "raw transcript must be purged once evaluation is terminal"
    assert "4111111111111111" not in dump.replace(" ", "")


def test_pending_conversation_does_not_expose_transcript(idle_handlers):
    idle_handlers.create_conversation(payload("c1", CARD_CALL))
    body = idle_handlers.get_conversation("c1").body
    assert body["status"] == "PENDING" and body["transcript"] is None
    assert idle_handlers.get_result("c1").status == 202


def test_duplicate_conflict_and_validation_status_codes(handlers):
    assert handlers.create_conversation(payload("c1")).status == 202
    dup = handlers.create_conversation(payload("c1"))
    assert dup.status == 200 and dup.body["duplicate"] is True
    assert handlers.create_conversation(payload("c1", "Agent: different text")).status == 409
    assert handlers.create_conversation(payload("c2"), "key-1").status == 202
    assert handlers.create_conversation(payload("c3"), "key-1").status == 409  # same key, other payload
    assert handlers.create_conversation({"conversation_id": "z"}).status == 422
    assert handlers.create_conversation("nope").status == 422


def test_idempotency_key_header_and_body_precedence(handlers):
    assert handlers.create_conversation(payload("k1", idempotency_key="body-key")).status == 202
    again = handlers.create_conversation(payload("k1", idempotency_key="body-key"))
    assert again.status == 200
    assert handlers.create_conversation(payload("k1"), "different-header-key").status == 409


def test_batch_reports_per_item_outcomes(handlers, runtime):
    items = [payload("b1"), payload("b2"), payload("b1"), {"conversation_id": "bad"}, payload("b2", "Agent: changed")]
    res = handlers.create_batch({"conversations": items})
    assert res.status == 200
    assert (res.body["accepted"], res.body["duplicate"], res.body["rejected"], res.body["conflict"]) == (2, 1, 1, 1)
    assert [r["outcome"] for r in res.body["results"]] == ["accepted", "accepted", "duplicate", "rejected", "conflict"]
    finish(runtime)
    assert handlers.create_batch([]).status == 422 and handlers.create_batch("x").status == 422
    assert handlers.create_batch(items[:1]).status == 200  # a bare JSON array is accepted too


def test_batch_size_limit(tmp_path):
    rt = Runtime(make_settings(tmp_path, max_batch_size=3, start_workers=False)).start()
    try:
        assert ApiHandlers(rt).create_batch({"conversations": [payload(f"x{i}") for i in range(4)]}).status == 413
    finally:
        rt.stop()


def test_evaluate_endpoint_is_synchronous_and_idempotent(idle_handlers, idle_runtime):
    idle_handlers.create_conversation(payload("e1", CARD_CALL))
    first = idle_handlers.evaluate("e1")
    assert first.status == 200 and first.body["already_evaluated"] is False
    second = idle_handlers.evaluate("e1")
    assert second.status == 200 and second.body["already_evaluated"] is True
    assert second.body["result"]["fingerprint"] == first.body["result"]["fingerprint"]
    assert idle_runtime.repo.count_evaluations("e1") == 1
    assert idle_handlers.evaluate("missing").status == 404


def test_queue_item_after_manual_evaluate_is_a_noop(idle_runtime, idle_handlers):
    idle_handlers.create_conversation(payload("e1"))
    idle_handlers.evaluate("e1")
    assert idle_runtime.pipeline.process("e1").status == "SKIPPED"
    assert idle_runtime.repo.count_evaluations("e1") == 1


def test_unknown_ids_return_404(handlers):
    for call in (handlers.get_conversation, handlers.get_result, handlers.audit):
        assert call("nope").status == 404


def test_audit_history_is_ordered_and_complete(handlers, runtime):
    handlers.create_conversation(payload("a1"))
    finish(runtime)
    events = [e["event"] for e in handlers.audit("a1").body["events"]]
    assert events == ["INGESTED", "CLAIMED", "COMPLETED"]


def test_analytics_summary_and_filters(handlers, runtime):
    for c in sample_conversations()[:30]:
        handlers.create_conversation(c)
    finish(runtime)
    s = handlers.analytics_summary({}).body
    assert s["total_conversations"] == 30 and s["evaluated"] == 30 and s["safe"] + s["flagged"] == 30
    assert sum(b["count"] for b in s["score_distribution"]) == 30
    assert sum(s["violations_by_severity"].values()) == s["violations_total"] == sum(s["violations_by_category"].values())
    agent = sorted(handlers.agents().body["agents"])[0]
    by_agent = handlers.analytics_summary({"agent_id": agent}).body
    assert 0 < by_agent["total_conversations"] < 30
    cat = next(iter(s["violations_by_category"]))
    filtered = handlers.analytics_summary({"category": cat}).body
    assert filtered["violations_by_category"] == {cat: s["violations_by_category"][cat]}
    assert handlers.analytics_summary({"severity": "bogus"}).status == 422
    assert handlers.analytics_summary({"date_from": "2999-01-01"}).body["total_conversations"] == 0


def test_violation_listing_and_pagination(handlers, runtime):
    for c in sample_conversations()[:30]:
        handlers.create_conversation(c)
    finish(runtime)
    page = handlers.list_violations({"limit": "5"}).body
    assert len(page["items"]) == 5 and page["items"][0]["severity"] in ("critical", "high")  # most severe first
    crit = handlers.list_violations({"severity": "critical"}).body["items"]
    assert crit and all(v["severity"] == "critical" for v in crit)
    assert handlers.list_violations({"limit": "0"}).status == 422


def test_results_listing_and_exports(handlers, runtime):
    for c in sample_conversations()[:12]:
        handlers.create_conversation(c)
    finish(runtime)
    items = handlers.list_results({"safety_status": "NON_COMPLIANT"}).body["items"]
    assert items and all(i["safety_status"] == "NON_COMPLIANT" for i in items)
    csv_out = handlers.export_audit({"format": "csv"})
    assert csv_out.content_type == "text/csv" and len(csv_out.body.strip().splitlines()) == 13
    assert handlers.export_audit({"format": "json"}).body["count"] == 12
    assert handlers.export_audit({"format": "xml"}).status == 422


def test_health_ready_metrics(handlers, runtime, idle_handlers):
    assert handlers.health().status == 200
    ready = handlers.ready()
    assert ready.status == 200 and ready.body["checks"]["database"] and ready.body["checks"]["workers_alive"] >= 1
    assert handlers.metrics().status == 200
    runtime.db.close()
    assert handlers.ready().status in (200, 503)  # sqlite reconnects lazily; must not raise


def test_startup_recovery_processes_conversations_left_pending(tmp_path):
    first = Runtime(make_settings(tmp_path, start_workers=False)).start()
    ApiHandlers(first).create_batch([payload(f"r{i}") for i in range(5)])
    first.stop()  # "crash": nothing was processed
    second = Runtime(make_settings(tmp_path)).start()
    try:
        finish(second)
        assert second.repo.count_by_status() == {"COMPLETED": 5}
    finally:
        second.stop()


def test_retention_purges_old_records_and_failed_raw(tmp_path):
    from src.security.retention import apply_retention
    rt = Runtime(make_settings(tmp_path)).start()
    try:
        h = ApiHandlers(rt)
        h.create_conversation(payload("old")); finish(rt)
        with rt.db.transaction() as tx:
            tx.execute("UPDATE conversations SET received_at='2000-01-01T00:00:00.000000Z' WHERE conversation_id='old'")
        out = apply_retention(rt.repo, rt.settings)
        assert out["records_purged"] == 1 and rt.repo.get_conversation("old") is None
        with rt.db.read() as tx:
            assert tx.fetchone("SELECT COUNT(*) AS n FROM violations WHERE conversation_id='old'")["n"] == 0
    finally:
        rt.stop()


def test_http_app_if_fastapi_is_installed(tmp_path, monkeypatch):
    """Runs against the real FastAPI app (skipped automatically where fastapi/httpx are not installed)."""
    pytest.importorskip("fastapi"); pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from src.main import create_app
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/http.db")
    with TestClient(create_app(make_settings(tmp_path, api_key="secret"))) as client:
        assert client.get("/health").status_code == 200 and client.get("/ready").status_code == 200
        assert client.post("/api/v1/conversations", json=payload("h1")).status_code == 401
        h = {"X-API-Key": "secret"}
        assert client.post("/api/v1/conversations", json=payload("h1"), headers=h).status_code == 202
        assert client.post("/api/v1/conversations", content="{not json", headers={**h, "Content-Type": "application/json"}).status_code == 422
        assert client.post("/api/v1/conversations", json=payload("h1"), headers=h).status_code == 200
        assert client.get("/api/v1/results/nope", headers=h).status_code == 404
        assert client.get("/openapi.json").status_code == 200
        for _ in range(100):
            if client.get("/api/v1/results/h1", headers=h).status_code == 200:
                break
            time.sleep(0.05)
        assert client.get("/api/v1/results/h1", headers=h).json()["status"] == "COMPLETED"
