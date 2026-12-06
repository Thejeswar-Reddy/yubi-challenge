"""Compliance scoring. Pure function of (findings, config) -> deterministic score/status.

Guarantees (each covered by invariant tests):
  * score is always finite and within [0, 100]
  * any mandatory (or critical penalised) finding => NON_COMPLIANT, whatever the numeric score
  * findings that need review can never yield COMPLIANT
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from src.detection.config import ScoringConfig
from src.models.domain import Finding
from src.models.enums import SEVERITY_RANK, SafetyStatus


@dataclass(frozen=True)
class Score:
    score: float
    status: str
    requires_review: bool


def clamp_score(value: float) -> float:
    if not math.isfinite(value):
        return 0.0  # fail closed
    return round(min(100.0, max(0.0, value)), 2)


def compute_score(findings: list[Finding], cfg: ScoringConfig) -> Score:
    seen: dict[str, int] = {}
    penalty = 0.0
    for f in findings:
        if not f.penalized:
            continue
        factor = 1.0 if seen.get(f.rule_id, 0) == 0 else cfg.repeat_factor
        seen[f.rule_id] = seen.get(f.rule_id, 0) + 1
        penalty += cfg.severity_penalty[f.severity] * cfg.category_weight.get(f.category, 1.0) * factor
    score = clamp_score(100.0 - penalty)

    mandatory_hit = any(f.mandatory or (f.penalized and f.severity == "critical") for f in findings)
    if mandatory_hit:
        score = min(score, clamp_score(cfg.mandatory_score_cap))
        return Score(score, SafetyStatus.NON_COMPLIANT.value, True)
    needs_review = any(f.requires_review or SEVERITY_RANK[f.severity] >= SEVERITY_RANK["high"] for f in findings)
    if score < cfg.review_min:
        return Score(score, SafetyStatus.NON_COMPLIANT.value, True)
    if score < cfg.compliant_min or needs_review:
        return Score(score, SafetyStatus.NEEDS_REVIEW.value, True)
    return Score(score, SafetyStatus.COMPLIANT.value, False)
