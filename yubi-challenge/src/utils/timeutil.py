"""UTC timestamp helpers. All stored timestamps use one fixed-width ISO-8601 format so
lexicographic comparison in SQL equals chronological comparison."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(_FMT)


def now_iso() -> str:
    return to_iso(utc_now())


def iso_ago(seconds: float) -> str:
    return to_iso(utc_now() - timedelta(seconds=seconds))


def normalize_timestamp(value: str) -> str:
    """Parse an ISO-8601 string (naive assumed UTC) and return the canonical stored form.
    Raises ValueError for anything unparsable."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    return to_iso(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
