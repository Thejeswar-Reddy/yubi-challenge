"""Optional API-key authentication (enabled when API_KEY is set)."""
from __future__ import annotations

import hmac


def is_authorized(expected_key: str | None, presented_key: str | None) -> bool:
    if not expected_key:  # auth disabled
        return True
    if not presented_key:
        return False
    return hmac.compare_digest(expected_key.encode(), presented_key.encode())
