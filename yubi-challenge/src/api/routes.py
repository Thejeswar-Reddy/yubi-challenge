"""FastAPI binding. Thin by design: every route delegates to ApiHandlers and returns its ApiResult."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from src.api.handlers import ApiHandlers, ApiResult
from src.api.schemas import BatchIn, ConversationIn
from src.security.auth import is_authorized


def _respond(result: ApiResult) -> Response:
    if result.content_type == "application/json":
        return JSONResponse(status_code=result.status, content=result.body, headers=result.headers)
    return Response(content=result.body, status_code=result.status, media_type=result.content_type, headers=result.headers)


def build_router(handlers: ApiHandlers) -> tuple[APIRouter, APIRouter]:
    def require_key(x_api_key: str | None = Header(default=None)) -> None:
        if not is_authorized(handlers.rt.settings.api_key, x_api_key):
            raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")

    api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_key)], tags=["conversations"])
    ops = APIRouter(tags=["ops"])

    @api.post("/conversations", status_code=202, summary="Ingest one conversation (idempotent)")
    def create_conversation(body: ConversationIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        return _respond(handlers.create_conversation(body.model_dump(), idempotency_key))

    @api.post("/conversations/batch", summary="Ingest up to MAX_BATCH_SIZE conversations; per-item outcomes")
    def create_batch(body: BatchIn):
        return _respond(handlers.create_batch(body.model_dump()))

    @api.get("/conversations/{conversation_id}", summary="Conversation record (masked transcript once evaluated)")
    def get_conversation(conversation_id: str):
        return _respond(handlers.get_conversation(conversation_id))

    @api.post("/evaluate/{conversation_id}", summary="Evaluate synchronously (idempotent; never double-records)")
    def evaluate(conversation_id: str):
        return _respond(handlers.evaluate(conversation_id))

    @api.get("/results", summary="List conversations with evaluation summary (filterable, paginated)")
    def list_results(request: Request):
        return _respond(handlers.list_results(dict(request.query_params)))

    @api.get("/results/{conversation_id}", summary="Evaluation result (202 while pending)")
    def get_result(conversation_id: str):
        return _respond(handlers.get_result(conversation_id))

    @api.get("/audit/{conversation_id}", summary="Audit trail for one conversation")
    def audit(conversation_id: str):
        return _respond(handlers.audit(conversation_id))

    @api.get("/analytics/summary", summary="Aggregate statistics (filters: date_from, date_to, agent_id, category, severity)")
    def analytics_summary(request: Request):
        return _respond(handlers.analytics_summary(dict(request.query_params)))

    @api.get("/violations", summary="Violation list (filterable, paginated)")
    def violations(request: Request):
        return _respond(handlers.list_violations(dict(request.query_params)))

    @api.get("/agents", summary="Known agent ids")
    def agents():
        return _respond(handlers.agents())

    @api.get("/export/audit", summary="Exportable audit report (format=csv|json)")
    def export_audit(request: Request):
        return _respond(handlers.export_audit(dict(request.query_params)))

    @api.get("/metrics", summary="Pipeline metrics")
    def metrics():
        return _respond(handlers.metrics())

    @ops.get("/health", summary="Liveness")
    def health():
        return _respond(handlers.health())

    @ops.get("/ready", summary="Readiness (database + workers)")
    def ready():
        return _respond(handlers.ready())

    return api, ops
