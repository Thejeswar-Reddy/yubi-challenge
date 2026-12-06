"""Deterministic toxicity / harmful-content detection (lexicon + patterns, leetspeak-aware).

method = deterministic_rule. Toxicity coming from the customer is recorded (and routed to review when
severe) but does not penalise the agent's compliance score."""
from __future__ import annotations

from src.detection.config import ToxicityConfig
from src.detection.textnorm import fold, map_span
from src.models.domain import ConversationInput, Finding
from src.models.enums import SEVERITY_RANK, Family, Method

MAX_HITS_PER_RULE_PER_TURN = 5


class ToxicityDetector:
    name = "toxicity"

    def __init__(self, config: ToxicityConfig):
        self.config = config

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        out: list[Finding] = []
        min_rank = SEVERITY_RANK[self.config.customer_review_min_severity]
        for idx, turn in enumerate(conversation.turns):
            if turn.speaker == "system":
                continue
            text, imap = fold(turn.text, leet=True)
            from_customer = turn.speaker == "customer"
            for rule in self.config.rules:
                for hits, m in enumerate(rule.regex.finditer(text)):
                    if hits >= MAX_HITS_PER_RULE_PER_TURN:
                        break
                    s, e = map_span(imap, m.start(), m.end())
                    out.append(Finding(
                        rule_id=rule.id, family=Family.TOXICITY.value, category=rule.category,
                        severity=rule.severity, speaker=turn.speaker, turn_index=idx, start=s, end=e,
                        explanation=f"{rule.explanation} (from {turn.speaker})",
                        method=Method.DETERMINISTIC_RULE.value,
                        mandatory=(not from_customer) and rule.severity == "critical",
                        penalized=(not from_customer) or self.config.customer_penalized,
                        requires_review=from_customer and SEVERITY_RANK[rule.severity] >= min_rank,
                        evidence=turn.text[s:e][:120]))
        return out
