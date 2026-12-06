"""All persistence operations. Every state change is a single atomic transaction and writes an
audit_log row, so no processing outcome can disappear silently."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from src.database.connection import Database, Tx
from src.models.domain import EvaluationResult, Turn
from src.models.enums import SEVERITY_RANK, TERMINAL_STATUSES
from src.utils.canonical import storage_json
from src.utils.timeutil import iso_ago, now_iso


@dataclass(frozen=True)
class Filters:
    date_from: str | None = None
    date_to: str | None = None
    agent_id: str | None = None
    category: str | None = None
    severity: str | None = None
    safety_status: str | None = None
    status: str | None = None


def _truncate(text: str, n: int = 500) -> str:
    return text if len(text) <= n else text[: n - 3] + "..."


class Repository:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _audit(tx: Tx, conversation_id: str, event: str, frm: str | None = None, to: str | None = None, detail: Any = None) -> None:
        tx.execute(
            "INSERT INTO audit_log (conversation_id, event, from_status, to_status, detail, ts) VALUES (?,?,?,?,?,?)",
            (conversation_id, event, frm, to, storage_json(detail) if detail is not None else None, now_iso()))

    @staticmethod
    def _conv_where(f: Filters, alias: str = "c", with_status: bool = True) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if f.date_from:
            where.append(f"{alias}.call_started_at >= ?"); params.append(f.date_from)
        if f.date_to:
            where.append(f"{alias}.call_started_at <= ?"); params.append(f.date_to)
        if f.agent_id:
            where.append(f"{alias}.agent_id = ?"); params.append(f.agent_id)
        if f.category or f.severity:
            sub, sp = "SELECT 1 FROM violations v WHERE v.conversation_id = " + alias + ".conversation_id", []
            if f.category:
                sub += " AND v.category = ?"; sp.append(f.category)
            if f.severity:
                sub += " AND v.severity = ?"; sp.append(f.severity)
            where.append(f"EXISTS ({sub})"); params.extend(sp)
        if with_status and f.status:
            where.append(f"{alias}.status = ?"); params.append(f.status)
        return where, params

    @staticmethod
    def _sql_where(where: list[str]) -> str:
        return (" WHERE " + " AND ".join(where)) if where else ""

    # ------------------------------------------------------------------ ingestion
    def insert_conversation(self, rec: dict[str, Any], raw_turns: list[Turn], warnings: tuple[str, ...] = ()) -> bool:
        """Insert as PENDING. Returns False (no row written) when conversation_id or idempotency_key already exists."""
        now = now_iso()
        raw = storage_json([{"speaker": t.speaker, "text": t.text, "timestamp": t.timestamp} for t in raw_turns])
        with self.db.transaction() as tx:
            inserted = tx.execute(
                """INSERT INTO conversations (conversation_id, idempotency_key, payload_hash, agent_id, customer_ref,
                   channel, call_started_at, received_at, updated_at, status, attempts, turn_count, transcript_chars, raw_turns)
                   VALUES (?,?,?,?,?,?,?,?,?,'PENDING',0,?,?,?) ON CONFLICT DO NOTHING""",
                (rec["conversation_id"], rec["idempotency_key"], rec["payload_hash"], rec["agent_id"], rec["customer_ref"],
                 rec["channel"], rec["call_started_at"] or now, now, now, len(raw_turns),
                 sum(len(t.text) for t in raw_turns), raw))
            if inserted:
                self._audit(tx, rec["conversation_id"], "INGESTED", None, "PENDING", {"warnings": list(warnings)} if warnings else None)
            return bool(inserted)

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self.db.read() as tx:
            return tx.fetchone(
                """SELECT conversation_id, idempotency_key, payload_hash, agent_id, customer_ref, channel, call_started_at,
                   received_at, updated_at, completed_at, status, attempts, last_error, turn_count, transcript_chars,
                   masked_turns FROM conversations WHERE conversation_id = ?""", (conversation_id,))

    def find_existing(self, conversation_id: str, idempotency_key: str) -> dict[str, Any] | None:
        with self.db.read() as tx:
            return tx.fetchone(
                """SELECT conversation_id, idempotency_key, payload_hash, status FROM conversations
                   WHERE idempotency_key = ? OR conversation_id = ? ORDER BY (idempotency_key = ?) DESC""",
                (idempotency_key, conversation_id, idempotency_key))

    def get_raw_turns(self, conversation_id: str) -> tuple[dict[str, Any], list[Turn]] | None:
        with self.db.read() as tx:
            row = tx.fetchone(
                """SELECT conversation_id, agent_id, customer_ref, channel, call_started_at, raw_turns, status
                   FROM conversations WHERE conversation_id = ?""", (conversation_id,))
        if not row or row["raw_turns"] is None:
            return None
        turns = [Turn(speaker=t["speaker"], text=t["text"], timestamp=t.get("timestamp")) for t in json.loads(row["raw_turns"])]
        return row, turns

    # ------------------------------------------------------------------ state machine
    def claim(self, conversation_id: str, *, allow_failed: bool = False) -> bool:
        """Atomically move PENDING (or FAILED_RECORDED when allow_failed) -> PROCESSING. Exactly one caller wins."""
        statuses = "('PENDING','FAILED_RECORDED')" if allow_failed else "('PENDING')"
        with self.db.transaction() as tx:
            rc = tx.execute(
                f"""UPDATE conversations SET status='PROCESSING', updated_at=?,
                    attempts = CASE WHEN status='FAILED_RECORDED' THEN 1 ELSE attempts + 1 END
                    WHERE conversation_id=? AND status IN {statuses} AND raw_turns IS NOT NULL""",
                (now_iso(), conversation_id))
            if rc:
                self._audit(tx, conversation_id, "CLAIMED", None, "PROCESSING")
            return bool(rc)

    def record_attempt_failure(self, conversation_id: str, attempt: int, error: str, will_retry: bool) -> None:
        with self.db.transaction() as tx:
            tx.execute("UPDATE conversations SET last_error=?, updated_at=? WHERE conversation_id=?",
                       (_truncate(error), now_iso(), conversation_id))
            self._audit(tx, conversation_id, "ATTEMPT_FAILED", detail={"attempt": attempt, "error": _truncate(error), "will_retry": will_retry})

    def bump_attempt(self, conversation_id: str) -> None:
        with self.db.transaction() as tx:
            tx.execute("UPDATE conversations SET attempts = attempts + 1, updated_at=? WHERE conversation_id=?",
                       (now_iso(), conversation_id))

    def complete(self, conversation_id: str, result: EvaluationResult, masked_turns: list[Turn], pii_rows: list[dict[str, Any]]) -> bool:
        """Persist evaluation + violations + PII detections + terminal status atomically.
        Returns False when an evaluation already exists (duplicate work is dropped, never double-recorded)."""
        now = now_iso()
        with self.db.transaction() as tx:
            conv = tx.fetchone("SELECT agent_id, call_started_at, status FROM conversations WHERE conversation_id=?", (conversation_id,))
            if conv is None:
                return False
            bucket = min(int(result.compliance_score // 10), 9)
            inserted = tx.execute(
                """INSERT INTO evaluations (conversation_id, agent_id, call_started_at, compliance_score, score_bucket,
                   safety_status, violation_count, max_severity, categories, requires_review, processing_ms, rules_version,
                   engine_version, fingerprint, result_json, evaluated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT (conversation_id) DO NOTHING""",
                (conversation_id, conv["agent_id"], conv["call_started_at"], result.compliance_score, bucket,
                 result.safety_status, result.violation_count, result.max_severity, storage_json(result.violation_categories),
                 int(result.requires_human_review), result.processing_ms, result.rules_version, result.engine_version,
                 result.fingerprint, storage_json(result.to_dict()), now))
            if not inserted:
                return False
            for v in result.violations:
                tx.execute(
                    """INSERT INTO violations (conversation_id, agent_id, call_started_at, rule_id, family, category, severity,
                       severity_rank, speaker, turn_index, span_start, span_end, explanation, method, confidence, mandatory,
                       penalized, requires_review, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (conversation_id, conv["agent_id"], conv["call_started_at"], v["rule_id"], v["family"], v["category"],
                     v["severity"], SEVERITY_RANK[v["severity"]], v["speaker"], v["turn_index"], v["span"][0], v["span"][1],
                     v["explanation"], v["method"], float(v["confidence"]), int(v["mandatory"]), int(v["penalized"]),
                     int(v["requires_review"]), v["evidence"]))
            for p in pii_rows:
                tx.execute(
                    """INSERT INTO pii_detections (conversation_id, agent_id, call_started_at, pii_type, speaker, turn_index,
                       span_start, span_end, critical, mask_action, is_violation) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (conversation_id, conv["agent_id"], conv["call_started_at"], p["pii_type"], p["speaker"], p["turn_index"],
                     p["span"][0], p["span"][1], int(p["critical"]), p["mask_action"], int(p["is_violation"])))
            masked = storage_json([{"speaker": t.speaker, "text": t.text, "timestamp": t.timestamp} for t in masked_turns])
            tx.execute(
                """UPDATE conversations SET status='COMPLETED', masked_turns=?, raw_turns=NULL, completed_at=?, updated_at=?,
                   last_error=NULL WHERE conversation_id=?""", (masked, now, now, conversation_id))
            self._audit(tx, conversation_id, "COMPLETED", conv["status"], "COMPLETED",
                        {"score": result.compliance_score, "safety_status": result.safety_status,
                         "violations": result.violation_count, "rules_version": result.rules_version})
            return True

    def mark_failed(self, conversation_id: str, error: str) -> bool:
        now = now_iso()
        with self.db.transaction() as tx:
            rc = tx.execute(
                """UPDATE conversations SET status='FAILED_RECORDED', last_error=?, updated_at=?, completed_at=?
                   WHERE conversation_id=? AND status IN ('PROCESSING','PENDING')""",
                (_truncate(error), now, now, conversation_id))
            if rc:
                self._audit(tx, conversation_id, "FAILED_RECORDED", "PROCESSING", "FAILED_RECORDED", {"error": _truncate(error)})
            return bool(rc)

    def release_stale(self, lease_seconds: float) -> list[str]:
        """Return abandoned PROCESSING rows (worker crashed / lease expired) to PENDING so they are never lost."""
        cutoff = iso_ago(lease_seconds)
        with self.db.transaction() as tx:
            rows = tx.fetchall("SELECT conversation_id FROM conversations WHERE status='PROCESSING' AND updated_at < ?", (cutoff,))
            ids = [r["conversation_id"] for r in rows]
            for cid in ids:
                tx.execute("UPDATE conversations SET status='PENDING', updated_at=? WHERE conversation_id=? AND status='PROCESSING'", (now_iso(), cid))
                self._audit(tx, cid, "LEASE_EXPIRED_REQUEUED", "PROCESSING", "PENDING")
            return ids

    def list_pending(self, limit: int = 1000, older_than_seconds: float = 0) -> list[str]:
        with self.db.read() as tx:
            rows = tx.fetchall(
                "SELECT conversation_id FROM conversations WHERE status='PENDING' AND received_at <= ? ORDER BY id LIMIT ?",
                (iso_ago(older_than_seconds), limit))
        return [r["conversation_id"] for r in rows]

    # ------------------------------------------------------------------ reads
    def get_evaluation(self, conversation_id: str) -> dict[str, Any] | None:
        with self.db.read() as tx:
            row = tx.fetchone("SELECT result_json FROM evaluations WHERE conversation_id=?", (conversation_id,))
        return json.loads(row["result_json"]) if row else None

    def count_evaluations(self, conversation_id: str) -> int:
        with self.db.read() as tx:
            return int(tx.fetchone("SELECT COUNT(*) AS n FROM evaluations WHERE conversation_id=?", (conversation_id,))["n"])

    def audit_history(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.db.read() as tx:
            rows = tx.fetchall("SELECT event, from_status, to_status, detail, ts FROM audit_log WHERE conversation_id=? ORDER BY id", (conversation_id,))
        for r in rows:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else None
        return rows

    def count_by_status(self) -> dict[str, int]:
        with self.db.read() as tx:
            rows = tx.fetchall("SELECT status, COUNT(*) AS n FROM conversations GROUP BY status")
        return {r["status"]: int(r["n"]) for r in rows}

    def list_conversations(self, f: Filters, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        where, params = self._conv_where(f, "c")
        if f.safety_status:
            where.append("e.safety_status = ?"); params.append(f.safety_status)
        sql = f"""SELECT c.conversation_id, c.agent_id, c.channel, c.call_started_at, c.received_at, c.status, c.attempts,
                  c.last_error, e.compliance_score, e.safety_status, e.violation_count, e.max_severity, e.categories,
                  e.processing_ms, e.rules_version
                  FROM conversations c LEFT JOIN evaluations e ON e.conversation_id = c.conversation_id
                  {self._sql_where(where)} ORDER BY c.call_started_at DESC, c.id DESC LIMIT ? OFFSET ?"""
        with self.db.read() as tx:
            rows = tx.fetchall(sql, [*params, limit, offset])
        for r in rows:
            r["categories"] = json.loads(r["categories"]) if r["categories"] else []
        return rows

    def list_violations(self, f: Filters, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        where, params = [], []
        for col, val, op in (("call_started_at", f.date_from, ">="), ("call_started_at", f.date_to, "<="),
                             ("agent_id", f.agent_id, "="), ("category", f.category, "="), ("severity", f.severity, "=")):
            if val:
                where.append(f"v.{col} {op} ?"); params.append(val)
        sql = f"""SELECT v.conversation_id, v.agent_id, v.call_started_at, v.rule_id, v.family, v.category, v.severity,
                  v.speaker, v.turn_index, v.span_start, v.span_end, v.explanation, v.method, v.confidence, v.mandatory,
                  v.penalized, v.requires_review, v.evidence FROM violations v {self._sql_where(where)}
                  ORDER BY v.severity_rank DESC, v.id DESC LIMIT ? OFFSET ?"""
        with self.db.read() as tx:
            return tx.fetchall(sql, [*params, limit, offset])

    def distinct_agents(self) -> list[str]:
        with self.db.read() as tx:
            return [r["agent_id"] for r in tx.fetchall("SELECT DISTINCT agent_id FROM conversations ORDER BY agent_id")]

    def summary(self, f: Filters) -> dict[str, Any]:
        c_where, c_params = self._conv_where(f, "c", with_status=False)
        e_where, e_params = self._conv_where(f, "e", with_status=False)
        v_where, v_params, p_where, p_params = [], [], [], []
        for col, val, op in (("call_started_at", f.date_from, ">="), ("call_started_at", f.date_to, "<="), ("agent_id", f.agent_id, "=")):
            if val:
                v_where.append(f"v.{col} {op} ?"); v_params.append(val)
                p_where.append(f"p.{col} {op} ?"); p_params.append(val)
        for col, val in (("category", f.category), ("severity", f.severity)):
            if val:
                v_where.append(f"v.{col} = ?"); v_params.append(val)
        with self.db.read() as tx:
            by_status = {r["status"]: int(r["n"]) for r in tx.fetchall(
                f"SELECT c.status AS status, COUNT(*) AS n FROM conversations c{self._sql_where(c_where)} GROUP BY c.status", c_params)}
            totals = tx.fetchone(
                f"""SELECT COUNT(*) AS n, AVG(e.compliance_score) AS avg_score, MIN(e.compliance_score) AS min_score,
                    SUM(CASE WHEN e.safety_status='COMPLIANT' THEN 1 ELSE 0 END) AS compliant,
                    SUM(CASE WHEN e.safety_status='NEEDS_REVIEW' THEN 1 ELSE 0 END) AS needs_review,
                    SUM(CASE WHEN e.safety_status='NON_COMPLIANT' THEN 1 ELSE 0 END) AS non_compliant,
                    AVG(e.processing_ms) AS avg_ms FROM evaluations e{self._sql_where(e_where)}""", e_params) or {}
            buckets = {int(r["score_bucket"]): int(r["n"]) for r in tx.fetchall(
                f"SELECT e.score_bucket AS score_bucket, COUNT(*) AS n FROM evaluations e{self._sql_where(e_where)} GROUP BY e.score_bucket", e_params)}
            vw = self._sql_where(v_where)

            def grouped(col: str, extra: str = "", extra_params: list[Any] | None = None, table: str = "violations v", where: str | None = None, wp: list[Any] | None = None) -> dict[str, int]:
                w = where if where is not None else vw
                clause = (w + (" AND " if w else " WHERE ") + extra) if extra else w
                params = [*(wp if wp is not None else v_params), *(extra_params or [])]
                rows = tx.fetchall(f"SELECT {col} AS k, COUNT(*) AS n FROM {table}{clause} GROUP BY {col} ORDER BY n DESC", params)
                return {str(r["k"]): int(r["n"]) for r in rows}

            by_category = grouped("v.category")
            by_family = grouped("v.family")
            by_severity = grouped("v.severity")
            by_rule = grouped("v.rule_id")
            toxicity = grouped("v.category", "v.family = ?", ["toxicity"])
            tox_speaker = grouped("v.speaker", "v.family = ?", ["toxicity"])
            pw = self._sql_where(p_where)
            pii_type = grouped("p.pii_type", table="pii_detections p", where=pw, wp=p_params)
            pii_speaker = grouped("p.speaker", table="pii_detections p", where=pw, wp=p_params)
            pii_viol = grouped("p.pii_type", "p.is_violation = 1", table="pii_detections p", where=pw, wp=p_params)
        evaluated = int(totals.get("n") or 0)
        compliant, review, non = (int(totals.get(k) or 0) for k in ("compliant", "needs_review", "non_compliant"))
        return {
            "total_conversations": sum(by_status.values()), "by_processing_status": by_status, "evaluated": evaluated,
            "safe": compliant, "flagged": review + non, "needs_review": review, "non_compliant": non,
            "failed_recorded": by_status.get("FAILED_RECORDED", 0),
            "average_score": round(float(totals["avg_score"]), 2) if totals.get("avg_score") is not None else None,
            "min_score": round(float(totals["min_score"]), 2) if totals.get("min_score") is not None else None,
            "average_processing_ms": round(float(totals["avg_ms"]), 3) if totals.get("avg_ms") is not None else None,
            "score_distribution": [{"bucket": f"{b * 10}-{b * 10 + 10 if b < 9 else 100}", "count": buckets.get(b, 0)} for b in range(10)],
            "violations_total": sum(by_category.values()), "violations_by_category": by_category,
            "violations_by_family": by_family, "violations_by_severity": by_severity, "violations_by_rule": by_rule,
            "toxicity_by_category": toxicity, "toxicity_by_speaker": tox_speaker,
            "pii_by_type": pii_type, "pii_by_speaker": pii_speaker, "pii_violations_by_type": pii_viol,
        }

    # ------------------------------------------------------------------ retention
    def purge_failed_raw(self, older_than_hours: float) -> int:
        """Drop retained raw transcripts of FAILED_RECORDED conversations after the retention window."""
        with self.db.transaction() as tx:
            rc = tx.execute(
                "UPDATE conversations SET raw_turns=NULL WHERE status='FAILED_RECORDED' AND raw_turns IS NOT NULL AND updated_at < ?",
                (iso_ago(older_than_hours * 3600),))
            if rc:
                self._audit(tx, "SYSTEM", "RAW_PURGED", detail={"rows": rc})
            return rc

    def purge_expired(self, retention_days: float) -> int:
        """Delete terminal conversations (and children) older than the retention window."""
        cutoff = iso_ago(retention_days * 86400)
        with self.db.transaction() as tx:
            ids = [r["conversation_id"] for r in tx.fetchall(
                "SELECT conversation_id FROM conversations WHERE status IN ('COMPLETED','FAILED_RECORDED') AND received_at < ?", (cutoff,))]
            for cid in ids:
                for table in ("violations", "pii_detections", "evaluations", "audit_log"):
                    tx.execute(f"DELETE FROM {table} WHERE conversation_id=?", (cid,))
                tx.execute("DELETE FROM conversations WHERE conversation_id=?", (cid,))
            if ids:
                self._audit(tx, "SYSTEM", "RETENTION_PURGED", detail={"conversations": len(ids), "cutoff": cutoff})
            return len(ids)
