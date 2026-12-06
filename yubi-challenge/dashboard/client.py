"""Dashboard data access: a thin HTTP client for the backend API plus pure DataFrame helpers.
Nothing here fabricates data - every figure comes from the API (and therefore the database)."""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd
import requests


class ApiError(RuntimeError):
    pass


def clean_params(filters: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in filters.items() if v not in (None, "", "All")}


class ApiClient:
    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-API-Key": api_key} if api_key else {}
        self.timeout = timeout

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> requests.Response:
        try:
            resp = requests.get(f"{self.base_url}{path}", params=clean_params(params or {}), headers=self.headers, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(f"cannot reach API at {self.base_url}: {exc}") from exc
        if resp.status_code >= 400:
            raise ApiError(f"{path} -> HTTP {resp.status_code}: {resp.text[:200]}")
        return resp

    def summary(self, filters: Mapping[str, Any]) -> dict[str, Any]:
        return self._get("/api/v1/analytics/summary", filters).json()

    def results(self, filters: Mapping[str, Any], limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
        return self._get("/api/v1/results", {**filters, "limit": limit, "offset": offset}).json()["items"]

    def violations(self, filters: Mapping[str, Any], limit: int = 200) -> list[dict[str, Any]]:
        return self._get("/api/v1/violations", {**filters, "limit": limit}).json()["items"]

    def conversation(self, cid: str) -> dict[str, Any]:
        return self._get(f"/api/v1/conversations/{cid}").json()

    def result(self, cid: str) -> dict[str, Any]:
        return self._get(f"/api/v1/results/{cid}").json()

    def audit(self, cid: str) -> list[dict[str, Any]]:
        return self._get(f"/api/v1/audit/{cid}").json()["events"]

    def agents(self) -> list[str]:
        return self._get("/api/v1/agents").json()["agents"]

    def export(self, filters: Mapping[str, Any], fmt: str) -> str:
        return self._get("/api/v1/export/audit", {**filters, "format": fmt}).text


def distribution_frame(mapping: Mapping[str, int], label: str = "label") -> pd.DataFrame:
    """{'a': 3} -> DataFrame(index=label, column 'count'). Empty mapping -> empty frame (no fake rows)."""
    if not mapping:
        return pd.DataFrame({"count": []}, index=pd.Index([], name=label))
    return pd.DataFrame({"count": list(mapping.values())}, index=pd.Index(list(mapping.keys()), name=label))


def score_frame(buckets: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame({"count": [b["count"] for b in buckets]}, index=pd.Index([b["bucket"] for b in buckets], name="score"))


def safe_vs_flagged(summary: Mapping[str, Any]) -> pd.DataFrame:
    return distribution_frame({"Safe (compliant)": summary["safe"], "Flagged": summary["flagged"]}, "outcome")


def results_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if not df.empty and "categories" in df:
        df["categories"] = df["categories"].apply(lambda c: ", ".join(c) if isinstance(c, list) else c)
    return df


def kpis(summary: Mapping[str, Any]) -> list[tuple[str, Any]]:
    return [
        ("Conversations", summary["total_conversations"]), ("Evaluated", summary["evaluated"]),
        ("Safe", summary["safe"]), ("Flagged", summary["flagged"]),
        ("Failed (recorded)", summary["failed_recorded"]),
        ("Avg score", summary["average_score"] if summary["average_score"] is not None else "n/a"),
    ]
