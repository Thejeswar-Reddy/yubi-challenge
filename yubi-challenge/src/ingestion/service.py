"""Idempotent ingestion: validate -> persist PENDING (atomically) -> enqueue. Never runs evaluation."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from src.database.repository import Repository
from src.ingestion.validation import Limits, ValidationFailure, validate_conversation
from src.models.domain import ConversationInput
from src.monitoring.metrics import Metrics
from src.queue.base import MessageQueue
from src.security.masking import pseudonymize
from src.utils.canonical import canonical_json, sha256_hex

log = logging.getLogger("ingestion")

ACCEPTED, DUPLICATE, CONFLICT, REJECTED = "accepted", "duplicate", "conflict", "rejected"


@dataclass
class SubmitResult:
    outcome: str
    conversation_id: str | None = None
    status: str | None = None
    errors: list[dict[str, str]] = field(default_factory=list)
    http_status: int = 202
    message: str = ""


def payload_hash(conv: ConversationInput) -> str:
    return sha256_hex(canonical_json({
        "conversation_id": conv.conversation_id, "agent_id": conv.agent_id, "customer_id": conv.customer_id,
        "timestamp": conv.call_started_at, "channel": conv.channel,
        "turns": [[t.speaker, t.text, t.timestamp] for t in conv.turns]}))


class IngestionService:
    def __init__(self, repo: Repository, queue: MessageQueue, metrics: Metrics, limits: Limits, pseudonym_secret: str):
        self.repo, self.queue, self.metrics = repo, queue, metrics
        self.limits, self.secret = limits, pseudonym_secret

    def submit(self, payload: Any, idempotency_key: str | None = None) -> SubmitResult:
        try:
            conv = validate_conversation(payload, self.limits)
        except ValidationFailure as exc:
            self.metrics.inc("ingest_rejected")
            return SubmitResult(REJECTED, errors=exc.errors, http_status=exc.status, message="validation failed")

        key = idempotency_key or (payload.get("idempotency_key") if isinstance(payload.get("idempotency_key"), str) else None) \
            or conv.conversation_id
        from src.ingestion.validation import sanitize_text
        key = sanitize_text(key).strip()[:200] or conv.conversation_id
        digest = payload_hash(conv)
        record = {
            "conversation_id": conv.conversation_id, "idempotency_key": key, "payload_hash": digest,
            "agent_id": conv.agent_id, "customer_ref": pseudonymize(conv.customer_id, self.secret),
            "channel": conv.channel, "call_started_at": conv.call_started_at}
        # The two UNIQUE constraints make this atomic even under concurrent identical submissions.
        if self.repo.insert_conversation(record, list(conv.turns), conv.warnings):
            self.metrics.inc("ingested")
            self.queue.put(conv.conversation_id)  # if the queue is full the sweeper re-enqueues from the DB
            return SubmitResult(ACCEPTED, conv.conversation_id, "PENDING", http_status=202)

        existing = self.repo.find_existing(conv.conversation_id, key)
        if existing and existing["idempotency_key"] == key and existing["payload_hash"] == digest:
            self.metrics.inc("ingest_duplicates")
            return SubmitResult(DUPLICATE, existing["conversation_id"], existing["status"], http_status=200,
                                message="duplicate request; existing record returned, nothing re-evaluated")
        self.metrics.inc("ingest_conflicts")
        reason = ("idempotency key reused with a different payload" if existing and existing["idempotency_key"] == key
                  else "conversation_id already exists with a different idempotency key or payload")
        return SubmitResult(CONFLICT, conv.conversation_id, existing["status"] if existing else None, http_status=409, message=reason)
