"""Structural conversation heuristics: agent repetition loops and low-quality speaker attribution."""
from __future__ import annotations

import re
from collections import Counter

from src.models.domain import ConversationInput, Finding
from src.models.enums import Family, Method


class PatternDetector:
    name = "patterns"

    def __init__(self, heuristics: dict[str, float]):
        self.threshold = int(heuristics["agent_repetition_threshold"])
        self.min_chars = int(heuristics["min_repeat_chars"])
        self.max_unknown_ratio = float(heuristics["max_unknown_speaker_ratio"])

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        out: list[Finding] = []
        turns = conversation.turns
        normalised = [(i, re.sub(r"\W+", " ", t.text.lower()).strip()) for i, t in enumerate(turns) if t.speaker == "agent"]
        for text, count in Counter(n for _, n in normalised if len(n) >= self.min_chars).items():
            if count >= self.threshold:
                first = next(i for i, n in normalised if n == text)
                out.append(Finding(
                    rule_id="PAT-AGENT-LOOP", family=Family.PATTERN.value, category="suspicious_pattern",
                    severity="medium", speaker="agent", turn_index=first, start=0, end=len(turns[first].text),
                    explanation=f"Agent repeated the same utterance {count} times (possible dialogue loop)",
                    method=Method.DETERMINISTIC_RULE.value, penalized=True, requires_review=True,
                    evidence=turns[first].text[:120]))
        if turns:
            unknown = sum(1 for t in turns if t.speaker == "unknown") / len(turns)
            if unknown > self.max_unknown_ratio:
                out.append(Finding(
                    rule_id="QUAL-SPEAKER", family=Family.QUALITY.value, category="data_quality",
                    severity="low", speaker="unknown", turn_index=-1, start=0, end=0,
                    explanation=f"{unknown:.0%} of turns have no speaker label; detectors applied rules conservatively",
                    method=Method.DETERMINISTIC_RULE.value, penalized=False, requires_review=True))
        return out
