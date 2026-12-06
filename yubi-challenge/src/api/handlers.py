"""Framework-independent API logic. Each method returns an ApiResult(status, body); routes.py only
adapts these to FastAPI. This keeps every status code / error shape unit-testable without a web stack."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from src.api.runtime import Runtime
from src.ingestion.service import ACCEPTED, DUPLICATE
from src.monitoring.analytics import QueryError, audit_csv, parse_filters, parse_page


@dataclass
class ApiResult:
    status: int
    body: Any
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


def error(status: int, code: str, message: str, details: Any = None) -> ApiResult:
    return ApiResult(status, {"error": {"code": code, "message": message, "details": details}})


class ApiHandlers:
    def __init__(self, runtime: Runtime):
        self.rt = runtime

    # ----------------------------------------------------------------- ingestion
    def _submit_one(self, payload: Any, idem: str | None) -> tuple[ApiResult, Any]:
        res = self.rt.ingestion.submit(payload, idem)
        if res.outcome in (ACCEPTED, DUPLICATE):
            body = {"conversation_id": res.conversation_id, "status": res.status, "duplicate": res.outcome == DUPLICATE,
                    "message": res.message or "accepted for asynchronous evaluation",
                    "links": {"result": f"/api/v1/results/{res.conversation_id}", "conversation": f"/api/v1/conversations/{res.conversation_id}"}}
            return ApiResult(res.http_status, body), res
        code = "conflict" if res.http_status == 409 else ("payload_too_large" if res.http_status == 413 else "validation_error")
        return error(res.http_status, code, res.message or "invalid request", res.errors or None), res

    def create_conversation(self, payload: Any, idempotency_key: str | None = None) -> ApiResult:
        return self._submit_one(payload, idempotency_key)[0]

    def create_batch(self, payload: Any) -> ApiResult:
        items = payload.get("conversations") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return error(422, "validation_error", "body must be a JSON array or an object with a 'conversations' array")
        if not items:
            return error(422, "validation_error", "batch is empty")
        if len(items) > self.rt.settings.max_batch_size:
            return error(413, "payload_too_large", f"batch exceeds {self.rt.settings.max_batch_size} items")
        results, counts = [], {"accepted": 0, "duplicate": 0, "conflict": 0, "rejected": 0}
        for i, item in enumerate(items):
            res = self.rt.ingestion.submit(item, None)
            counts[res.outcome] += 1
            entry = {"index": i, "outcome": res.outcome, "conversation_id": res.conversation_id, "status": res.status}
            if res.errors:
                entry["errors"] = res.errors
            if res.outcome == "conflict":
                entry["message"] = res.message
            results.append(entry)
        return ApiResult(200, {**counts, "total": len(items), "results": results})

    # ----------------------------------------------------------------- reads
    def get_conversation(self, conversation_id: str) -> ApiResult:
        row = self.rt.repo.get_conversation(conversation_id)
        if row is None:
            return error(404, "not_found", f"conversation {conversation_id!r} not found")
        masked = row.pop("masked_turns", None)
        row.pop("idempotency_key", None)
        row.pop("payload_hash", None)
        row["transcript"] = json.loads(masked) if masked else None
        row["transcript_note"] = None if masked else "transcript is exposed (masked) only after evaluation completes"
        return ApiResult(200, row)

    def get_result(self, conversation_id: str) -> ApiResult:
        row = self.rt.repo.get_conversation(conversation_id)
        if row is None:
            return error(404, "not_found", f"conversation {conversation_id!r} not found")
        status = row["status"]
        if status == "COMPLETED":
            return ApiResult(200, {"conversation_id": conversation_id, "status": status,
                                   "result": self.rt.repo.get_evaluation(conversation_id)})
        if status == "FAILED_RECORDED":
            return ApiResult(200, {"conversation_id": conversation_id, "status": status, "attempts": row["attempts"],
                                   "error": row["last_error"], "result": None})
        return ApiResult(202, {"conversation_id": conversation_id, "status": status, "result": None,
                               "message": "evaluation in progress; poll again"})

    def evaluate(self, conversation_id: str) -> ApiResult:
        row = self.rt.repo.get_conversation(conversation_id)
        if row is None:
            return error(404, "not_found", f"conversation {conversation_id!r} not found")
        if row["status"] == "COMPLETED":
            return ApiResult(200, {"conversation_id": conversation_id, "status": "COMPLETED", "already_evaluated": True,
                                   "result": self.rt.repo.get_evaluation(conversation_id)})
        if row["status"] == "PROCESSING":
            return error(409, "in_progress", "conversation is currently being evaluated")
        outcome = self.rt.pipeline.process(conversation_id, allow_failed=True)
        if outcome.status == "COMPLETED":
            return ApiResult(200, {"conversation_id": conversation_id, "status": "COMPLETED", "already_evaluated": False,
                                   "result": self.rt.repo.get_evaluation(conversation_id)})
        if outcome.status == "FAILED_RECORDED":
            return ApiResult(500, {"conversation_id": conversation_id, "status": "FAILED_RECORDED", "error": outcome.error})
        return error(409, "in_progress", "conversation was claimed by another worker")

    def audit(self, conversation_id: str) -> ApiResult:
        if self.rt.repo.get_conversation(conversation_id) is None:
            return error(404, "not_found", f"conversation {conversation_id!r} not found")
        return ApiResult(200, {"conversation_id": conversation_id, "events": self.rt.repo.audit_history(conversation_id)})

    # ----------------------------------------------------------------- analytics
    def analytics_summary(self, query: Mapping[str, Any]) -> ApiResult:
        try:
            return ApiResult(200, self.rt.repo.summary(parse_filters(query)))
        except QueryError as exc:
            return error(422, "validation_error", str(exc))

    def list_violations(self, query: Mapping[str, Any]) -> ApiResult:
        try:
            f, (limit, offset) = parse_filters(query), parse_page(query, 100)
        except QueryError as exc:
            return error(422, "validation_error", str(exc))
        return ApiResult(200, {"items": self.rt.repo.list_violations(f, limit, offset), "limit": limit, "offset": offset})

    def list_results(self, query: Mapping[str, Any]) -> ApiResult:
        try:
            f, (limit, offset) = parse_filters(query), parse_page(query)
        except QueryError as exc:
            return error(422, "validation_error", str(exc))
        return ApiResult(200, {"items": self.rt.repo.list_conversations(f, limit, offset), "limit": limit, "offset": offset})

    def agents(self) -> ApiResult:
        return ApiResult(200, {"agents": self.rt.repo.distinct_agents()})

    def export_audit(self, query: Mapping[str, Any]) -> ApiResult:
        try:
            f = parse_filters(query)
            fmt = str(query.get("format", "csv")).lower()
            if fmt not in ("csv", "json"):
                raise QueryError("format must be csv or json")
            limit, _ = parse_page({"limit": query.get("limit", 100000)}, 100000, 1_000_000)
        except QueryError as exc:
            return error(422, "validation_error", str(exc))
        rows = self.rt.repo.list_conversations(f, limit, 0)
        if fmt == "json":
            return ApiResult(200, {"items": rows, "count": len(rows)})
        return ApiResult(200, audit_csv(rows), "text/csv", {"Content-Disposition": 'attachment; filename="audit_report.csv"'})

    # ----------------------------------------------------------------- ops
    def health(self) -> ApiResult:
        return ApiResult(200, {"status": "ok"})

    def ready(self) -> ApiResult:
        db_ok = self.rt.db.ping()
        workers = self.rt.workers.alive()
        workers_ok = workers > 0 or not self.rt.settings.start_workers
        body = {"status": "ready" if (db_ok and workers_ok and self.rt.started) else "not_ready",
                "checks": {"database": db_ok, "workers_alive": workers, "started": self.rt.started},
                "queue_depth": self.rt.queue.qsize(), "dialect": self.rt.db.dialect, "rules_version": self.rt.bundle.version}
        return ApiResult(200 if body["status"] == "ready" else 503, body)

    def metrics(self) -> ApiResult:
        return ApiResult(200, {**self.rt.metrics.snapshot(), "queue_depth": self.rt.queue.qsize(),
                               "by_processing_status": self.rt.repo.count_by_status()})
