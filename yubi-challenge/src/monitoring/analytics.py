"""Query-string -> Filters parsing and audit export formatting."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any, Mapping

from src.database.repository import Filters
from src.models.enums import SEVERITY_RANK
from src.utils.timeutil import normalize_timestamp


class QueryError(ValueError):
    pass


def _ts(value: str, end_of_day: bool) -> str:
    try:
        if len(value) == 10:
            value += "T23:59:59.999999" if end_of_day else "T00:00:00"
        return normalize_timestamp(value)
    except (ValueError, TypeError) as exc:
        raise QueryError(f"invalid timestamp {value!r}; use ISO-8601") from exc


def parse_filters(query: Mapping[str, Any]) -> Filters:
    def val(name: str) -> str | None:
        v = query.get(name)
        return str(v).strip() if v not in (None, "") else None
    severity = val("severity")
    if severity and severity not in SEVERITY_RANK:
        raise QueryError(f"severity must be one of {sorted(SEVERITY_RANK)}")
    safety = val("safety_status")
    if safety and safety not in {"COMPLIANT", "NEEDS_REVIEW", "NON_COMPLIANT"}:
        raise QueryError("safety_status must be COMPLIANT, NEEDS_REVIEW or NON_COMPLIANT")
    status = val("status")
    if status and status not in {"PENDING", "PROCESSING", "COMPLETED", "FAILED_RECORDED"}:
        raise QueryError("status must be PENDING, PROCESSING, COMPLETED or FAILED_RECORDED")
    return Filters(
        date_from=_ts(val("date_from"), False) if val("date_from") else None,
        date_to=_ts(val("date_to"), True) if val("date_to") else None,
        agent_id=val("agent_id"), category=val("category"), severity=severity, safety_status=safety, status=status)


def parse_page(query: Mapping[str, Any], default_limit: int = 50, max_limit: int = 500) -> tuple[int, int]:
    try:
        limit = int(query.get("limit", default_limit))
        offset = int(query.get("offset", 0))
    except (TypeError, ValueError) as exc:
        raise QueryError("limit and offset must be integers") from exc
    if not (1 <= limit <= max_limit) or offset < 0:
        raise QueryError(f"limit must be 1..{max_limit} and offset >= 0")
    return limit, offset


AUDIT_COLUMNS = ["conversation_id", "agent_id", "channel", "call_started_at", "status", "attempts", "safety_status",
                 "compliance_score", "violation_count", "max_severity", "categories", "processing_ms", "rules_version", "last_error"]


def audit_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(AUDIT_COLUMNS)
    for r in rows:
        writer.writerow([("|".join(r[c]) if c == "categories" else r.get(c, "")) if r.get(c) is not None else "" for c in AUDIT_COLUMNS])
    return buf.getvalue()
