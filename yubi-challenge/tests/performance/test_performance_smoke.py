"""Coarse regression guards (generous thresholds so they pass on slow CI); real numbers come from scripts/run_benchmarks.py."""
import time

import pytest

from src.api.handlers import ApiHandlers
from src.api.runtime import Runtime
from src.ingestion.validation import validate_conversation
from tests.conftest import make_settings
from tests.helpers import sample_conversations

pytestmark = pytest.mark.performance


def test_average_evaluation_latency_is_small(evaluator):
    convs = [validate_conversation(c) for c in sample_conversations()] * 5
    started = time.perf_counter()
    for c in convs:
        evaluator.evaluate(c)
    assert (time.perf_counter() - started) / len(convs) < 0.05  # < 50 ms average per conversation


def test_burst_of_300_drains_through_queue_and_workers(tmp_path):
    rt = Runtime(make_settings(tmp_path, worker_concurrency=4)).start()
    try:
        corpus = sample_conversations()
        started = time.perf_counter()
        handlers = ApiHandlers(rt)
        for i in range(300):
            handlers.create_conversation({**corpus[i % len(corpus)], "conversation_id": f"burst-{i}"})
        submit_seconds = time.perf_counter() - started
        assert rt.wait_idle(120)
        assert rt.repo.count_by_status() == {"COMPLETED": 300}
        assert submit_seconds < 30  # ingestion does not wait for evaluation
    finally:
        rt.stop()
