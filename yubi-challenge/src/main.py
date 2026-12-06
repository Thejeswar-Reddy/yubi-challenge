"""ASGI entrypoint:  uvicorn src.main:app   (always run as a module so the package `src` is importable)."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.api.handlers import ApiHandlers
from src.api.routes import build_router
from src.api.runtime import Runtime
from src.utils.config import Settings
from src.utils.logging import setup_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    setup_logging(settings.log_level, settings.log_json)
    runtime = Runtime(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        runtime.start()
        yield
        runtime.stop()

    app = FastAPI(
        title="Voice Agent Safety & Invariant Verification", version="1.0.0", lifespan=lifespan,
        description="Continuously audits autonomous voice-agent conversations for policy, PII, toxicity and "
                    "unsupported-claim violations. Mandatory checks are deterministic; every result is traceable.")
    app.state.runtime = runtime
    api, ops = build_router(ApiHandlers(runtime))
    app.include_router(api)
    app.include_router(ops)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details: Any = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"error": {"code": "validation_error", "message": "malformed request", "details": details}})

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": "http_error", "message": str(exc.detail), "details": None}})

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "unexpected server error", "details": None}})

    return app


app = create_app()
