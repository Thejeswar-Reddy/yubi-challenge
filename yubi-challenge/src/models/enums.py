"""Shared enumerations."""
from __future__ import annotations

from enum import Enum


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}


class ProcessingStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED_RECORDED = "FAILED_RECORDED"


TERMINAL_STATUSES = frozenset({ProcessingStatus.COMPLETED.value, ProcessingStatus.FAILED_RECORDED.value})


class SafetyStatus(str, Enum):
    COMPLIANT = "COMPLIANT"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NON_COMPLIANT = "NON_COMPLIANT"


class Method(str, Enum):
    """How a finding was produced. Only deterministic rules may enforce mandatory invariants."""

    DETERMINISTIC_RULE = "deterministic_rule"
    DETERMINISTIC_VALIDATOR = "deterministic_validator"  # regex + checksum (Luhn / Verhoeff / IBAN)
    RETRIEVAL_HEURISTIC = "retrieval_heuristic"  # lexical retrieval; advisory, needs human review
    MODEL = "model"  # reserved for optional ML detectors plugged in via the Detector protocol


class Family(str, Enum):
    PII = "pii"
    POLICY = "policy"
    TOXICITY = "toxicity"
    GROUNDING = "grounding"
    PATTERN = "pattern"
    QUALITY = "quality"
