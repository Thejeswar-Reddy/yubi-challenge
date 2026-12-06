"""Test helpers (plain functions, importable as tests.helpers)."""
from __future__ import annotations

import json
from pathlib import Path

from src.ingestion.validation import Limits, validate_conversation
from src.models.domain import ConversationInput

ROOT = Path(__file__).resolve().parent.parent
RECORDING = "Agent: Welcome. This call may be recorded for quality purposes.\n"


def conv(transcript: str, channel: str = "text", cid: str = "t1", limits: Limits | None = None) -> ConversationInput:
    """Build a ConversationInput from 'Agent: ...\\nCustomer: ...' text (text channel avoids the recording-notice rule)."""
    return validate_conversation({"conversation_id": cid, "agent_id": "agent-x", "channel": channel, "transcript": transcript}, limits)


def payload(cid: str = "c1", transcript: str | None = None, **extra) -> dict:
    return {"conversation_id": cid, "agent_id": "agent-1", "channel": "text",
            "transcript": transcript if transcript is not None else "Agent: Hello.\nCustomer: Hi.", **extra}


def sample_conversations() -> list[dict]:
    return json.loads((ROOT / "sample_data" / "conversations.json").read_text(encoding="utf-8"))["conversations"]


def rule_ids(result) -> set[str]:
    return {v["rule_id"] for v in result.violations}


def evaluate(evaluator, transcript: str, **kw):
    return evaluator.evaluate(conv(transcript, **kw)).result
