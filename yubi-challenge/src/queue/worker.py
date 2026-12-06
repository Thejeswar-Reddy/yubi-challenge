"""Background worker pool + sweeper (crash recovery and back-pressure relief)."""
from __future__ import annotations

import logging
import threading

from src.database.repository import Repository
from src.evaluation.pipeline import EvaluationPipeline
from src.queue.base import MessageQueue

log = logging.getLogger("worker")


class WorkerPool:
    def __init__(self, queue: MessageQueue, pipeline: EvaluationPipeline, repo: Repository, concurrency: int,
                 sweep_interval: float, lease_seconds: float):
        self.queue, self.pipeline, self.repo = queue, pipeline, repo
        self.concurrency, self.sweep_interval, self.lease_seconds = concurrency, sweep_interval, lease_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def recover(self) -> int:
        """Re-queue stale PROCESSING rows and every PENDING row (startup recovery + sweeper body)."""
        self.repo.release_stale(self.lease_seconds)
        count = 0
        for cid in self.repo.list_pending(limit=100000):
            count += int(self.queue.put(cid))
        return count

    def start(self) -> None:
        self._stop.clear()
        for i in range(self.concurrency):
            t = threading.Thread(target=self._work, name=f"eval-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        sweeper = threading.Thread(target=self._sweep, name="sweeper", daemon=True)
        sweeper.start()
        self._threads.append(sweeper)

    def _work(self) -> None:
        while not self._stop.is_set():
            item = self.queue.get(timeout=0.2)
            if item is None:
                continue
            try:
                self.pipeline.process(item)
            except Exception:  # noqa: BLE001 - pipeline records its own failures; this is a last resort
                log.exception("unexpected worker error", extra={"conversation_id": item})
            finally:
                self.queue.task_done(item)

    def _sweep(self) -> None:
        while not self._stop.wait(self.sweep_interval):
            try:
                self.recover()
            except Exception:  # noqa: BLE001
                log.exception("sweeper iteration failed")

    def alive(self) -> int:
        return sum(1 for t in self._threads if t.is_alive() and t.name.startswith("eval-worker"))

    def stop(self, drain_timeout: float = 10.0) -> None:
        if self._threads:  # nothing to drain when no workers were started
            self.queue.join(drain_timeout)  # leftovers stay PENDING in the DB and are recovered on next start
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2)
        self._threads.clear()
