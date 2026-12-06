"""In-process bounded queue with de-duplication of ids that are already waiting."""
from __future__ import annotations

import queue as std_queue  # stdlib (absolute import; always start the app as `src.main`, never `python src/main.py`)
import threading
import time

from src.queue.base import MessageQueue


class LocalQueue(MessageQueue):
    def __init__(self, maxsize: int = 10000):
        self._q: std_queue.Queue[str] = std_queue.Queue(maxsize=maxsize)
        self._waiting: set[str] = set()
        self._lock = threading.Lock()

    def put(self, item: str) -> bool:
        with self._lock:
            if item in self._waiting:
                return False
            try:
                self._q.put_nowait(item)
            except std_queue.Full:
                return False
            self._waiting.add(item)
            return True

    def get(self, timeout: float) -> str | None:
        try:
            item = self._q.get(timeout=timeout)
        except std_queue.Empty:
            return None
        with self._lock:
            self._waiting.discard(item)
        return item

    def task_done(self, item: str) -> None:
        self._q.task_done()

    def qsize(self) -> int:
        return self._q.qsize()

    def join(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._q.unfinished_tasks:
            if deadline is not None and time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True
