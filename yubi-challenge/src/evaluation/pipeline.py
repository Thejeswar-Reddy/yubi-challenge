"""Claim -> evaluate -> persist, with retries + exponential backoff and an explicit FAILED_RECORDED end state."""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Callable

from src.database.repository import Repository
from src.evaluation.engine import SafetyEvaluator
from src.models.domain import ConversationInput, EvaluationResult
from src.models.enums import ProcessingStatus
from src.monitoring.metrics import Metrics
from src.utils.config import Settings

log = logging.getLogger("pipeline")


@dataclass
class ProcessOutcome:
    status: str  # COMPLETED | FAILED_RECORDED | SKIPPED
    result: EvaluationResult | None = None
    error: str | None = None


class EvaluationPipeline:
    def __init__(self, repo: Repository, evaluator: SafetyEvaluator, metrics: Metrics, settings: Settings,
                 sleep: Callable[[float], None] = time.sleep):
        self.repo, self.evaluator, self.metrics, self.settings, self._sleep = repo, evaluator, metrics, settings, sleep

    def backoff_delay(self, attempt: int) -> float:
        base = min(self.settings.backoff_max_seconds, self.settings.backoff_base_seconds * (2 ** (attempt - 1)))
        return base * (0.5 + random.random() / 2)  # jitter avoids synchronised retry storms

    def process(self, conversation_id: str, *, allow_failed: bool = False) -> ProcessOutcome:
        if not self.repo.claim(conversation_id, allow_failed=allow_failed):
            return ProcessOutcome("SKIPPED")  # someone else owns it, or it is already terminal
        max_attempts = max(1, self.settings.max_attempts)
        last_error = ""
        for attempt in range(1, max_attempts + 1):
            try:
                if attempt > 1:
                    self.repo.bump_attempt(conversation_id)
                loaded = self.repo.get_raw_turns(conversation_id)
                if loaded is None:
                    raise RuntimeError("raw transcript unavailable (purged or conversation missing)")
                row, turns = loaded
                conv = ConversationInput(
                    conversation_id=conversation_id, agent_id=row["agent_id"], customer_id=None,
                    call_started_at=row["call_started_at"], channel=row["channel"], turns=tuple(turns))
                outcome = self.evaluator.evaluate(conv)
                stored = self.repo.complete(conversation_id, outcome.result, outcome.masked_turns, outcome.result.pii_detections)
                self.metrics.inc("completed" if stored else "duplicate_work_dropped")
                self.metrics.observe_latency(outcome.result.processing_ms)
                return ProcessOutcome(ProcessingStatus.COMPLETED.value, outcome.result)
            except Exception as exc:  # noqa: BLE001 - every failure must be recorded, never swallowed
                last_error = f"{type(exc).__name__}: {exc}"
                will_retry = attempt < max_attempts
                log.warning("evaluation attempt failed", extra={"conversation_id": conversation_id, "attempt": attempt, "error": last_error})
                try:
                    self.repo.record_attempt_failure(conversation_id, attempt, last_error, will_retry)
                except Exception:  # noqa: BLE001
                    log.exception("could not record attempt failure")
                if will_retry:
                    self.metrics.inc("retries")
                    self._sleep(self.backoff_delay(attempt))
        try:
            self.repo.mark_failed(conversation_id, last_error)
        except Exception:  # noqa: BLE001 - DB outage: row stays PROCESSING and the lease sweeper re-queues it
            log.exception("could not mark conversation failed; lease expiry will requeue it")
            return ProcessOutcome("SKIPPED", error=last_error)
        self.metrics.inc("failed_recorded")
        return ProcessOutcome(ProcessingStatus.FAILED_RECORDED.value, error=last_error)
