"""Central safety evaluation engine: runs every detector, scores, and builds a traceable result."""
from __future__ import annotations

import time
from collections import Counter

from src.detection.base import Detector
from src.detection.config import RuleBundle
from src.detection.grounding import GroundingDetector
from src.detection.patterns import PatternDetector
from src.detection.pii import PiiDetector
from src.detection.policy import PolicyDetector
from src.detection.toxicity import ToxicityDetector
from src.evaluation.scoring import compute_score
from src.models.domain import ConversationInput, EvaluationOutcome, EvaluationResult, Finding
from src.models.enums import SEVERITY_RANK, Family, Method
from src.utils.canonical import canonical_json, sha256_hex
from src.utils.timeutil import now_iso

ENGINE_VERSION = "1.0.0"


class SafetyEvaluator:
    def __init__(self, bundle: RuleBundle, extra_detectors: list[Detector] | None = None):
        self.bundle = bundle
        self.pii = PiiDetector(bundle.pii)
        self.detectors: list[Detector] = [
            PolicyDetector(bundle.policy), ToxicityDetector(bundle.toxicity),
            GroundingDetector(bundle.grounding), PatternDetector(bundle.policy.heuristics),
            *(extra_detectors or []),
        ]

    # ------------------------------------------------------------------------------
    def evaluate(self, conversation: ConversationInput) -> EvaluationOutcome:
        started = time.perf_counter()
        pii = self.pii.analyze(conversation)
        findings: list[Finding] = list(pii.findings)
        for detector in self.detectors:  # a failing detector raises: failures are never swallowed
            findings.extend(detector.detect(conversation))
        if not any(t.text.strip() for t in conversation.turns):
            findings.append(Finding(
                rule_id="SYS-EMPTY", family=Family.QUALITY.value, category="data_quality", severity="low",
                speaker="unknown", turn_index=-1, start=0, end=0,
                explanation="Transcript has no analysable content; compliance cannot be certified",
                method=Method.DETERMINISTIC_RULE.value, penalized=False, requires_review=True))

        # A sentence that merely contains PII digits is not a product claim: drop overlapping grounding hits.
        pii_spans = [(d.turn_index, d.start, d.end) for d in pii.detections]
        findings = [f for f in findings if not (
            f.family == Family.GROUNDING.value
            and any(ti == f.turn_index and s < f.end and f.start < e for ti, s, e in pii_spans))]

        findings, truncated = self._cap(findings)
        findings.sort(key=lambda f: (f.turn_index, f.start, f.rule_id))
        scoring = self.bundle.scoring
        score = compute_score(findings, scoring)

        evidence_masker = self.pii.mask_text
        violations = []
        for f in findings:
            d = f.to_dict()
            d["evidence"] = evidence_masker(d["evidence"]) if d["evidence"] else ""  # never persist raw PII
            violations.append(d)
        categories = sorted({f.category for f in findings})
        severity_counts = Counter(f.severity for f in findings)
        max_sev = max((f.severity for f in findings), key=lambda s: SEVERITY_RANK[s], default=None)

        result = EvaluationResult(
            conversation_id=conversation.conversation_id, compliance_score=score.score, safety_status=score.status,
            violation_count=len(findings), violation_categories=categories,
            severity_summary={s: severity_counts.get(s, 0) for s in SEVERITY_RANK},
            max_severity=max_sev, requires_human_review=score.requires_review, violations=violations,
            pii_detections=[d.to_dict() for d in pii.detections],
            recommended_actions=self._actions(categories, score.status),
            processing_ms=0.0, rules_version=self.bundle.version, engine_version=ENGINE_VERSION,
            fingerprint="", findings_truncated=truncated)
        result.fingerprint = self.fingerprint(result)
        result.processing_ms = round((time.perf_counter() - started) * 1000, 3)
        result.evaluated_at = now_iso()
        return EvaluationOutcome(result=result, masked_turns=pii.masked_turns)

    # ------------------------------------------------------------------------------
    def _cap(self, findings: list[Finding]) -> tuple[list[Finding], bool]:
        limit = self.bundle.scoring.max_findings_per_rule
        counts: Counter[str] = Counter()
        kept, truncated = [], False
        for f in findings:
            counts[f.rule_id] += 1
            if counts[f.rule_id] <= limit:
                kept.append(f)
            else:
                truncated = True
        return kept, truncated

    def _actions(self, categories: list[str], status: str) -> list[str]:
        actions: list[str] = []
        for source in (*(self.bundle.scoring.actions.get(c, []) for c in categories),
                       self.bundle.scoring.status_actions.get(status, [])):
            for action in source:
                if action not in actions:
                    actions.append(action)
        return actions

    @staticmethod
    def fingerprint(result: EvaluationResult) -> str:
        """Hash of every deterministic output field (excludes timing and wall-clock stamps)."""
        payload = result.to_dict()
        for volatile in ("processing_ms", "evaluated_at", "fingerprint"):
            payload.pop(volatile)
        return sha256_hex(canonical_json(payload))
