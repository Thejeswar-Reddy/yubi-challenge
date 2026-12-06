import json

import pytest

from dashboard.client import clean_params, distribution_frame, kpis, results_frame, safe_vs_flagged, score_frame
from src.ingestion.parsing import normalize_speaker, parse_transcript_text
from src.ingestion.transcription import SidecarTranscriber, TranscriptionError
from src.ingestion.validation import Limits, ValidationFailure, sanitize_text, validate_conversation
from src.monitoring.analytics import QueryError, audit_csv, parse_filters, parse_page
from src.monitoring.metrics import Metrics, percentile
from src.queue.local import LocalQueue
from src.security.auth import is_authorized
from src.security.masking import pseudonymize
from tests.helpers import payload


def fails(p, limits=None):
    with pytest.raises(ValidationFailure) as exc:
        validate_conversation(p, limits)
    return exc.value


# ---------------------------------------------------------------- validation
def test_valid_turns_and_transcript_forms_are_equivalent():
    a = validate_conversation({"conversation_id": "a", "turns": [{"speaker": "Agent", "text": "hi"}, {"speaker": "caller", "text": "yo"}]})
    b = validate_conversation({"conversation_id": "a", "transcript": "Agent: hi\nCaller: yo"})
    assert [(t.speaker, t.text) for t in a.turns] == [(t.speaker, t.text) for t in b.turns] == [("agent", "hi"), ("customer", "yo")]


@pytest.mark.parametrize("bad", [None, [], "str", 5, {}, {"conversation_id": ""}, {"conversation_id": "a b"}, {"conversation_id": 7, "transcript": "x"},
                                 {"conversation_id": "a"}, {"conversation_id": "a", "turns": []}, {"conversation_id": "a", "turns": "x"},
                                 {"conversation_id": "a", "turns": [1]}, {"conversation_id": "a", "turns": [{"text": 5}]},
                                 {"conversation_id": "a", "transcript": "   \n  "}, {"conversation_id": "a", "transcript": 5},
                                 {"conversation_id": "a", "transcript": "x", "timestamp": "yesterday"},
                                 {"conversation_id": "a", "transcript": "x", "channel": "fax"},
                                 {"conversation_id": "a", "transcript": "x", "turns": [{"text": "y"}]},
                                 {"conversation_id": "a", "transcript": "x", "agent_id": ["list"]}])
def test_malformed_payloads_are_rejected_with_field_errors(bad):
    err = fails(bad)
    assert err.status == 422 and err.errors and all({"field", "message"} <= e.keys() for e in err.errors)


def test_size_limits_return_413():
    assert fails(payload(transcript="Agent: " + "x" * 200), Limits(max_transcript_chars=100)).status == 413
    assert fails({"conversation_id": "a", "turns": [{"text": "x"}] * 5}, Limits(max_turns=3)).status == 413


def test_missing_speaker_becomes_unknown_with_warning():
    c = validate_conversation({"conversation_id": "a", "turns": [{"text": "hello"}, {"speaker": "martian", "text": "x"}]})
    assert [t.speaker for t in c.turns] == ["unknown", "unknown"]
    assert sum("speaker" in w for w in c.warnings) == 2


def test_sanitize_removes_nul_and_surrogates():
    assert sanitize_text("a\x00b\x07c") == "a b c"
    assert "\ud800" not in sanitize_text("x\ud800y")
    sanitize_text("x\ud800y").encode("utf-8")  # must be encodable for PostgreSQL


def test_parse_transcript_continuation_and_unlabeled_prefix():
    turns = parse_transcript_text("preamble text\nAgent: hello\nthere\nCustomer: ok")
    assert [(t.speaker, t.text) for t in turns] == [("unknown", "preamble text"), ("agent", "hello there"), ("customer", "ok")]
    assert normalize_speaker(None) == ("unknown", False) and normalize_speaker("BOT") == ("agent", True)


def test_timestamps_normalised_to_utc():
    c = validate_conversation(payload(timestamp="2026-12-01T10:00:00+05:30"))
    assert c.call_started_at == "2026-12-01T04:30:00.000000Z"


# ---------------------------------------------------------------- queue / metrics / security
def test_queue_dedupes_waiting_ids_and_is_bounded():
    q = LocalQueue(maxsize=2)
    assert q.put("a") and not q.put("a") and q.put("b") and not q.put("c")
    assert q.qsize() == 2 and q.get(0.01) == "a"
    assert q.put("a")  # once consumed it can be queued again
    q.task_done("a")


def test_queue_get_times_out_and_join():
    q = LocalQueue()
    assert q.get(0.01) is None
    q.put("x"); item = q.get(0.01)
    assert not q.join(0.05)
    q.task_done(item)
    assert q.join(0.5)


def test_percentiles_and_metrics():
    assert percentile([1, 2, 3, 4], 50) == 2.5 and percentile([], 99) == 0.0 and percentile([7], 99) == 7
    m = Metrics(); m.inc("x", 2); m.observe_latency(1.0)
    snap = m.snapshot()
    assert snap["counters"]["x"] == 2 and snap["evaluation_latency_ms"]["samples"] == 1


def test_pseudonymize_is_keyed_and_stable():
    a, b = pseudonymize("cust-1", "k1"), pseudonymize("cust-1", "k2")
    assert a == pseudonymize("cust-1", "k1") and a != b and "cust-1" not in a and pseudonymize(None, "k") is None


def test_api_key_logic():
    assert is_authorized(None, None) and is_authorized("s", "s")
    assert not is_authorized("s", None) and not is_authorized("s", "x")


# ---------------------------------------------------------------- analytics parsing / transcription / dashboard
def test_filter_and_paging_parsing():
    f = parse_filters({"date_from": "2026-12-01", "date_to": "2026-12-02", "severity": "high", "agent_id": " a1 "})
    assert f.date_from.startswith("2026-12-01T00:00:00") and f.date_to.startswith("2026-12-02T23:59:59") and f.agent_id == "a1"
    for bad in ({"severity": "huge"}, {"date_from": "nope"}, {"safety_status": "X"}, {"status": "X"}):
        with pytest.raises(QueryError):
            parse_filters(bad)
    assert parse_page({}) == (50, 0)
    for bad in ({"limit": "0"}, {"limit": "x"}, {"offset": "-1"}, {"limit": "99999"}):
        with pytest.raises(QueryError):
            parse_page(bad)


def test_audit_csv_roundtrip():
    out = audit_csv([{"conversation_id": "c1", "categories": ["a", "b"], "compliance_score": 80.0}])
    lines = out.strip().splitlines()
    assert lines[0].startswith("conversation_id,") and "a|b" in lines[1] and "80.0" in lines[1]


def test_sidecar_transcriber(tmp_path):
    audio = tmp_path / "call.wav"; audio.write_bytes(b"RIFF")
    with pytest.raises(TranscriptionError):
        SidecarTranscriber().transcribe(str(audio))
    (tmp_path / "call.json").write_text(json.dumps([{"speaker": "agent", "text": "hello"}, {"speaker": "x", "text": ""}]))
    turns = SidecarTranscriber().transcribe(str(audio))
    assert [(t.speaker, t.text) for t in turns] == [("agent", "hello")]
    with pytest.raises(TranscriptionError):
        SidecarTranscriber().transcribe(str(tmp_path / "missing.wav"))


def test_dashboard_frames_use_only_supplied_data():
    summary = {"total_conversations": 0, "evaluated": 0, "safe": 0, "flagged": 0, "failed_recorded": 0, "average_score": None}
    assert dict(kpis(summary))["Avg score"] == "n/a" and distribution_frame({}).empty
    assert list(safe_vs_flagged({"safe": 3, "flagged": 1})["count"]) == [3, 1]
    assert list(score_frame([{"bucket": "0-10", "count": 2}])["count"]) == [2]
    assert results_frame([{"categories": ["a", "b"]}])["categories"][0] == "a, b"
    assert clean_params({"a": "All", "b": "", "c": None, "d": 1}) == {"d": 1}
