"""Pydantic request models. They are deliberately lenient (Any-typed, extras allowed) so that FastAPI
never rejects a request before the domain validator can return precise, field-level errors, while
still producing a useful OpenAPI/Swagger schema."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TurnIn(BaseModel):
    speaker: str | None = Field(None, examples=["agent"])
    text: Any = Field(..., examples=["Hello, this call may be recorded for quality purposes."])
    timestamp: str | None = None


class ConversationIn(BaseModel):
    model_config = ConfigDict(extra="allow", json_schema_extra={"example": {
        "conversation_id": "call-0001", "agent_id": "agent-7", "customer_id": "cust-42",
        "timestamp": "2026-12-01T10:15:00Z", "channel": "voice",
        "turns": [{"speaker": "agent", "text": "Hello, this call may be recorded for quality purposes."},
                  {"speaker": "customer", "text": "What is the fee for a replacement debit card?"},
                  {"speaker": "agent", "text": "A replacement debit card costs 200 rupees."}]}})
    conversation_id: Any = None
    agent_id: Any = None
    customer_id: Any = None
    timestamp: Any = None
    channel: Any = None
    turns: Any = None
    transcript: Any = Field(None, description="Alternative to 'turns': 'Agent: ...\\nCustomer: ...' text")
    idempotency_key: Any = None


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    conversations: list[Any]
