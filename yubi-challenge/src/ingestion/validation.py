"""Validation + normalisation of inbound conversation payloads.

Never raises for bad input other than ValidationFailure, which carries field-level errors.
Sanitisation guarantees stored text is safe for PostgreSQL (no NUL, no lone surrogates).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from src.ingestion.parsing import normalize_speaker, parse_transcript_text
from src.models.domain import ConversationInput, Turn
from src.utils.timeutil import normalize_timestamp

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
_CHANNELS = {"voice", "text"}


class ValidationFailure(Exception):
    def __init__(self, errors: list[dict[str, str]], status: int = 422):
        super().__init__("; ".join(f"{e['field']}: {e['message']}" for e in errors))
        self.errors = errors
        self.status = status


@dataclass(frozen=True)
class Limits:
    max_transcript_chars: int = 500_000
    max_turns: int = 5000


def sanitize_text(text: str) -> str:
    """Replace NULs / control chars (except \\t \\n) and lone surrogates."""
    text = text.encode("utf-8", "replace").decode("utf-8")
    return "".join(" " if (ord(c) < 32 and c not in "\t\n") or c == "\x7f" else c for c in text)


def _err(field: str, message: str) -> dict[str, str]:
    return {"field": field, "message": message}


def validate_conversation(payload: Any, limits: Limits | None = None) -> ConversationInput:
    limits = limits or Limits()
    if not isinstance(payload, dict):
        raise ValidationFailure([_err("body", "request body must be a JSON object")])

    errors: list[dict[str, str]] = []
    warnings: list[str] = []

    cid = payload.get("conversation_id")
    if not isinstance(cid, str) or not _ID_RE.match(cid):
        errors.append(_err("conversation_id", "required string, 1-128 chars of [A-Za-z0-9._:-]"))

    agent_id = payload.get("agent_id")
    if isinstance(agent_id, str):
        agent_id = sanitize_text(agent_id)  # PostgreSQL TEXT cannot hold NUL
    if agent_id is None:
        agent_id = "unknown"
        warnings.append("agent_id missing; defaulted to 'unknown'")
    elif not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 128:
        errors.append(_err("agent_id", "must be a non-empty string up to 128 chars"))
        agent_id = "unknown"

    customer_id = payload.get("customer_id")
    if isinstance(customer_id, str):
        customer_id = sanitize_text(customer_id)
    if customer_id is not None and (not isinstance(customer_id, str) or not customer_id.strip() or len(customer_id) > 128):
        errors.append(_err("customer_id", "must be a non-empty string up to 128 chars"))
        customer_id = None

    started = payload.get("timestamp")
    if started is not None:
        try:
            started = normalize_timestamp(started)
        except (ValueError, TypeError):
            errors.append(_err("timestamp", "must be an ISO-8601 timestamp"))
            started = None

    channel = payload.get("channel", "voice")
    if channel not in _CHANNELS:
        errors.append(_err("channel", f"must be one of {sorted(_CHANNELS)}"))
        channel = "voice"

    if "metadata" in payload and not isinstance(payload["metadata"], dict):
        errors.append(_err("metadata", "must be an object when provided"))

    turns: list[Turn] = []
    raw_turns, raw_text = payload.get("turns"), payload.get("transcript")
    if raw_turns is not None and raw_text is not None:
        errors.append(_err("turns", "provide either 'turns' or 'transcript', not both"))
    elif raw_turns is not None:
        if not isinstance(raw_turns, list):
            errors.append(_err("turns", "must be an array of {speaker, text} objects"))
        elif len(raw_turns) > limits.max_turns:
            raise ValidationFailure([_err("turns", f"too many turns (max {limits.max_turns})")], status=413)
        else:
            for i, item in enumerate(raw_turns):
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    errors.append(_err(f"turns[{i}]", "must be an object with a string 'text'"))
                    continue
                speaker, known = normalize_speaker(item.get("speaker"))
                if not known:
                    warnings.append(f"turns[{i}]: missing/unrecognised speaker label -> 'unknown'")
                ts = item.get("timestamp")
                if ts is not None:
                    try:
                        ts = normalize_timestamp(ts)
                    except (ValueError, TypeError):
                        errors.append(_err(f"turns[{i}].timestamp", "must be an ISO-8601 timestamp"))
                        ts = None
                text = sanitize_text(item["text"]).strip()
                if text:
                    turns.append(Turn(speaker=speaker, text=text, timestamp=ts))
    elif raw_text is not None:
        if not isinstance(raw_text, str):
            errors.append(_err("transcript", "must be a string"))
        else:
            turns = parse_transcript_text(sanitize_text(raw_text))
            if any(t.speaker == "unknown" for t in turns):
                warnings.append("transcript contains unlabeled text -> speaker 'unknown'")
    else:
        errors.append(_err("turns", "one of 'turns' or 'transcript' is required"))

    if not errors:
        if not turns:
            errors.append(_err("turns", "transcript must contain at least one non-empty turn"))
        elif sum(len(t.text) for t in turns) > limits.max_transcript_chars:
            raise ValidationFailure(
                [_err("turns", f"transcript exceeds {limits.max_transcript_chars} characters")], status=413
            )
    if errors:
        raise ValidationFailure(errors)

    return ConversationInput(
        conversation_id=cid, agent_id=agent_id.strip(), customer_id=customer_id.strip() if customer_id else None,
        call_started_at=started, channel=channel, turns=tuple(turns), warnings=tuple(warnings),
    )
