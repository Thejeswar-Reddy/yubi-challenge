"""Composition root (framework-free so scripts, tests and the ASGI app share one wiring)."""
from __future__ import annotations

import logging

from src.database.connection import Database
from src.database.repository import Repository
from src.database.schema import init_schema
from src.detection.config import load_bundle
from src.evaluation.engine import SafetyEvaluator
from src.evaluation.pipeline import EvaluationPipeline
from src.ingestion.service import IngestionService
from src.ingestion.validation import Limits
from src.monitoring.metrics import Metrics
from src.queue.local import LocalQueue
from src.queue.worker import WorkerPool
from src.security.retention import apply_retention
from src.utils.config import Settings

log = logging.getLogger("runtime")


class Runtime:
    def __init__(self, settings: Settings, evaluator: SafetyEvaluator | None = None):
        self.settings = settings
        self.bundle = load_bundle(settings.config_dir)
        self.evaluator = evaluator or SafetyEvaluator(self.bundle)
        self.db = Database(settings.database_url)
        init_schema(self.db)
        self.repo = Repository(self.db)
        self.metrics = Metrics()
        self.queue = LocalQueue(settings.queue_maxsize)
        self.pipeline = EvaluationPipeline(self.repo, self.evaluator, self.metrics, settings)
        self.ingestion = IngestionService(
            self.repo, self.queue, self.metrics,
            Limits(settings.max_transcript_chars, settings.max_turns), settings.pseudonym_secret)
        self.workers = WorkerPool(self.queue, self.pipeline, self.repo, settings.worker_concurrency,
                                  settings.sweep_interval_seconds, settings.lease_seconds)
        self.started = False

    def start(self) -> "Runtime":
        log.info("retention applied", extra=apply_retention(self.repo, self.settings))
        recovered = self.workers.recover()
        if self.settings.start_workers:
            self.workers.start()
        self.started = True
        log.info("runtime started", extra={"recovered": recovered, "workers": self.settings.worker_concurrency,
                                           "rules_version": self.bundle.version, "dialect": self.db.dialect})
        return self

    def wait_idle(self, timeout: float = 60.0) -> bool:
        """Block until the queue drains and no conversation is PENDING/PROCESSING (used by scripts/tests)."""
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            counts = self.repo.count_by_status()
            if self.queue.qsize() == 0 and not counts.get("PENDING") and not counts.get("PROCESSING"):
                return True
            time.sleep(0.02)
        return False

    def stop(self) -> None:
        self.workers.stop()
        self.db.close()
        self.started = False
