"""Canonical JSON + hashing helpers used for idempotency payload hashes and fingerprints."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def storage_json(obj: Any) -> str:
    """JSON for DB TEXT columns. ASCII-escaped so lone surrogates / NULs can never break a driver."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
