"""Plain, framework-free domain objects."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Turn:
    speaker: str  # agent | customer | system | unknown
    text: str
    timestamp: str | None = None


@dataclass(frozen=True)
class ConversationInput:
    conversation_id: str
    agent_id: str
    customer_id: str | None
    call_started_at: str | None
    channel: str
    turns: tuple[Turn, ...]
    warnings: tuple[str, ...] = ()

    @property
    def total_chars(self) -> int:
        return sum(len(t.text) for t in self.turns)


@dataclass(frozen=True)
class Finding:
    rule_id: str
    family: str
    category: str
    severity: str
    speaker: str
    turn_index: int  # -1 for conversation-level findings
    start: int
    end: int
    explanation: str
    method: str
    confidence: float = 1.0
    mandatory: bool = False
    penalized: bool = True
    requires_review: bool = False
    evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "family": self.family,
            "category": self.category,
            "severity": self.severity,
            "speaker": self.speaker,
            "turn_index": self.turn_index,
            "span": [self.start, self.end],
            "explanation": self.explanation,
            "method": self.method,
            "confidence": round(self.confidence, 4),
            "mandatory": self.mandatory,
            "penalized": self.penalized,
            "requires_review": self.requires_review,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class PiiDetection:
    pii_type: str
    speaker: str
    turn_index: int
    start: int
    end: int
    critical: bool
    mask_action: str
    is_violation: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "pii_type": self.pii_type,
            "speaker": self.speaker,
            "turn_index": self.turn_index,
            "span": [self.start, self.end],
            "critical": self.critical,
            "mask_action": self.mask_action,
            "is_violation": self.is_violation,
        }


@dataclass
class EvaluationResult:
    conversation_id: str
    compliance_score: float
    safety_status: str
    violation_count: int
    violation_categories: list[str]
    severity_summary: dict[str, int]
    max_severity: str | None
    requires_human_review: bool
    violations: list[dict[str, Any]]
    pii_detections: list[dict[str, Any]]
    recommended_actions: list[str]
    processing_ms: float
    rules_version: str
    engine_version: str
    fingerprint: str
    findings_truncated: bool = False
    evaluated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "compliance_score": self.compliance_score,
            "safety_status": self.safety_status,
            "violation_count": self.violation_count,
            "violation_categories": self.violation_categories,
            "severity_summary": self.severity_summary,
            "max_severity": self.max_severity,
            "requires_human_review": self.requires_human_review,
            "violations": self.violations,
            "pii_detections": self.pii_detections,
            "recommended_actions": self.recommended_actions,
            "processing_ms": self.processing_ms,
            "rules_version": self.rules_version,
            "engine_version": self.engine_version,
            "fingerprint": self.fingerprint,
            "findings_truncated": self.findings_truncated,
            "evaluated_at": self.evaluated_at,
        }


@dataclass
class EvaluationOutcome:
    result: EvaluationResult
    masked_turns: list[Turn] = field(default_factory=list)
