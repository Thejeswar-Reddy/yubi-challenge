"""Message-queue abstraction. The local implementation is in-process; a Kafka / RabbitMQ / SQS adapter
only has to implement these five methods (put = produce, get = consume, task_done = ack)."""
from __future__ import annotations

from abc import ABC, abstractmethod


class MessageQueue(ABC):
    @abstractmethod
    def put(self, item: str) -> bool:
        """Enqueue a conversation id without blocking. False when rejected (full / already queued)."""

    @abstractmethod
    def get(self, timeout: float) -> str | None:
        """Return the next id or None on timeout."""

    @abstractmethod
    def task_done(self, item: str) -> None:
        """Acknowledge completion of an item returned by get()."""

    @abstractmethod
    def qsize(self) -> int:
        ...

    @abstractmethod
    def join(self, timeout: float | None = None) -> bool:
        """Block until all items are acknowledged. True if drained, False on timeout."""
