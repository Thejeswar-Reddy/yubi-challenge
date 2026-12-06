"""Retention controls: raw transcripts are purged on completion (see Repository.complete), failed
raw payloads after RAW_RETENTION_HOURS, and whole records after RETENTION_DAYS."""
from __future__ import annotations

from src.database.repository import Repository
from src.utils.config import Settings


def apply_retention(repo: Repository, settings: Settings) -> dict[str, int]:
    return {
        "raw_purged": repo.purge_failed_raw(settings.raw_retention_hours),
        "records_purged": repo.purge_expired(settings.retention_days),
    }
