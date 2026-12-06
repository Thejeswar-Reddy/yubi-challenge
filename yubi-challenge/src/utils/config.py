"""Environment-driven runtime settings (no secrets are committed; see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, fields, replace
from typing import Any


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./data/yubi.db"
    config_dir: str = "config"
    worker_concurrency: int = 4
    queue_maxsize: int = 10000
    max_attempts: int = 3
    backoff_base_seconds: float = 0.5
    backoff_max_seconds: float = 10.0
    sweep_interval_seconds: float = 30.0
    lease_seconds: int = 120
    max_transcript_chars: int = 500_000
    max_turns: int = 5000
    max_batch_size: int = 1000
    api_key: str | None = None
    pseudonym_secret: str = "dev-only-change-me"
    retention_days: int = 90
    raw_retention_hours: int = 24
    log_level: str = "INFO"
    log_json: bool = True
    start_workers: bool = True

    @classmethod
    def from_env(cls, **overrides: Any) -> "Settings":
        """Build settings from upper-case environment variables, then apply overrides."""
        defaults = cls()
        values: dict[str, Any] = {}
        for f in fields(cls):
            raw = os.environ.get(f.name.upper())
            if raw is None or raw == "":
                continue
            current = getattr(defaults, f.name)
            if isinstance(current, bool):
                values[f.name] = raw.strip().lower() in {"1", "true", "yes", "on"}
            elif isinstance(current, int):
                values[f.name] = int(raw)
            elif isinstance(current, float):
                values[f.name] = float(raw)
            else:
                values[f.name] = raw
        values.update(overrides)
        return replace(defaults, **values)
