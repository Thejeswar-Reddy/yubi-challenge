"""Schema + indexes. Constraints enforce invariants even if application code is bypassed:
UNIQUE(conversation_id), UNIQUE(idempotency_key), one evaluation per conversation, score in [0, 100]."""
from __future__ import annotations

from src.database.connection import Database


def schema_statements(dialect: str) -> list[str]:
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if dialect == "sqlite" else "BIGSERIAL PRIMARY KEY"
    return [
        f"""CREATE TABLE IF NOT EXISTS conversations (
            id {pk},
            conversation_id TEXT NOT NULL UNIQUE,
            idempotency_key TEXT NOT NULL UNIQUE,
            payload_hash TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            customer_ref TEXT,
            channel TEXT NOT NULL,
            call_started_at TEXT NOT NULL,
            received_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL CHECK (status IN ('PENDING','PROCESSING','COMPLETED','FAILED_RECORDED')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            turn_count INTEGER NOT NULL,
            transcript_chars INTEGER NOT NULL,
            raw_turns TEXT,
            masked_turns TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS evaluations (
            id {pk},
            conversation_id TEXT NOT NULL UNIQUE REFERENCES conversations(conversation_id),
            agent_id TEXT NOT NULL,
            call_started_at TEXT NOT NULL,
            compliance_score DOUBLE PRECISION NOT NULL CHECK (compliance_score >= 0 AND compliance_score <= 100),
            score_bucket INTEGER NOT NULL,
            safety_status TEXT NOT NULL,
            violation_count INTEGER NOT NULL,
            max_severity TEXT,
            categories TEXT NOT NULL,
            requires_review INTEGER NOT NULL,
            processing_ms DOUBLE PRECISION NOT NULL,
            rules_version TEXT NOT NULL,
            engine_version TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            result_json TEXT NOT NULL,
            evaluated_at TEXT NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS violations (
            id {pk},
            conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
            agent_id TEXT NOT NULL,
            call_started_at TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            family TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            severity_rank INTEGER NOT NULL,
            speaker TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            span_start INTEGER NOT NULL,
            span_end INTEGER NOT NULL,
            explanation TEXT NOT NULL,
            method TEXT NOT NULL,
            confidence DOUBLE PRECISION NOT NULL,
            mandatory INTEGER NOT NULL,
            penalized INTEGER NOT NULL,
            requires_review INTEGER NOT NULL,
            evidence TEXT NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS pii_detections (
            id {pk},
            conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id),
            agent_id TEXT NOT NULL,
            call_started_at TEXT NOT NULL,
            pii_type TEXT NOT NULL,
            speaker TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            span_start INTEGER NOT NULL,
            span_end INTEGER NOT NULL,
            critical INTEGER NOT NULL,
            mask_action TEXT NOT NULL,
            is_violation INTEGER NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS audit_log (
            id {pk},
            conversation_id TEXT NOT NULL,
            event TEXT NOT NULL,
            from_status TEXT,
            to_status TEXT,
            detail TEXT,
            ts TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ix_conv_status ON conversations(status, received_at)",
        "CREATE INDEX IF NOT EXISTS ix_conv_agent ON conversations(agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_conv_started ON conversations(call_started_at)",
        "CREATE INDEX IF NOT EXISTS ix_eval_agent ON evaluations(agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_eval_started ON evaluations(call_started_at)",
        "CREATE INDEX IF NOT EXISTS ix_eval_status ON evaluations(safety_status)",
        "CREATE INDEX IF NOT EXISTS ix_eval_bucket ON evaluations(score_bucket)",
        "CREATE INDEX IF NOT EXISTS ix_viol_conv ON violations(conversation_id)",
        "CREATE INDEX IF NOT EXISTS ix_viol_category ON violations(category, severity)",
        "CREATE INDEX IF NOT EXISTS ix_viol_agent ON violations(agent_id, call_started_at)",
        "CREATE INDEX IF NOT EXISTS ix_viol_family ON violations(family)",
        "CREATE INDEX IF NOT EXISTS ix_pii_conv ON pii_detections(conversation_id)",
        "CREATE INDEX IF NOT EXISTS ix_pii_type ON pii_detections(pii_type)",
        "CREATE INDEX IF NOT EXISTS ix_audit_conv ON audit_log(conversation_id, ts)",
    ]


def init_schema(db: Database) -> None:
    with db.transaction() as tx:
        if db.dialect == "postgres":
            tx.execute("SELECT pg_advisory_xact_lock(727274)")  # serialise concurrent replicas
        for statement in schema_statements(db.dialect):
            tx.execute(statement)
