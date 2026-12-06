"""Data-protection helpers."""
from __future__ import annotations

import hashlib
import hmac


def pseudonymize(value: str | None, secret: str) -> str | None:
    """Keyed one-way pseudonym for identifiers (customer ids are never stored in the clear)."""
    if value is None:
        return None
    return "cust_" + hmac.new(secret.encode(), value.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:16]
