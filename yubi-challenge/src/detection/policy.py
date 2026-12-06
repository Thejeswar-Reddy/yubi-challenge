"""Configurable policy engine. All rules come from policies.yaml; nothing here is rule-specific."""
from __future__ import annotations

from src.detection.config import PolicyConfig, PolicyRule
from src.detection.textnorm import fold, map_span, sentence_bounds
from src.models.domain import ConversationInput, Finding
from src.models.enums import Method

MAX_HITS_PER_RULE_PER_TURN = 5


def speaker_applies(rule_speakers: tuple[str, ...], speaker: str) -> bool:
    """Unlabelled speakers are always included (fail-closed: never silently skipped)."""
    return speaker == "unknown" or speaker in rule_speakers


class PolicyDetector:
    name = "policy"

    def __init__(self, config: PolicyConfig):
        self.config = config

    def _finding(self, rule: PolicyRule, speaker: str, idx: int, start: int, end: int, evidence: str, extra: str = "") -> Finding:
        return Finding(
            rule_id=rule.id, family=rule.family, category=rule.category, severity=rule.severity,
            speaker=speaker, turn_index=idx, start=start, end=end,
            explanation=f"{rule.explanation}{extra}", method=Method.DETERMINISTIC_RULE.value,
            mandatory=rule.mandatory, penalized=rule.penalized,
            requires_review=rule.requires_review, evidence=evidence[:200])

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        folded = [fold(t.text) for t in conversation.turns]
        findings: list[Finding] = []
        for rule in self.config.rules:
            if rule.channels and conversation.channel not in rule.channels:
                continue
            if rule.type == "forbidden_phrase":
                findings += self._forbidden(rule, conversation, folded)
            elif rule.type == "disclosure_required":
                findings += self._disclosure(rule, conversation, folded)
            elif rule.type == "require_before":
                findings += self._require_before(rule, conversation, folded)
        return findings

    def _forbidden(self, rule, conv, folded) -> list[Finding]:
        out: list[Finding] = []
        for idx, turn in enumerate(conv.turns):
            if not speaker_applies(rule.speakers, turn.speaker):
                continue
            text, imap = folded[idx]
            hits = 0
            for pattern in rule.patterns:
                for m in pattern.finditer(text):
                    if hits >= MAX_HITS_PER_RULE_PER_TURN:
                        break
                    if rule.exclude_patterns:
                        s0, s1 = sentence_bounds(text, m.start(), m.end())
                        if any(x.search(text, s0, s1) for x in rule.exclude_patterns):
                            continue
                    s, e = map_span(imap, m.start(), m.end())
                    out.append(self._finding(rule, turn.speaker, idx, s, e, turn.text[s:e]))
                    hits += 1
        return out

    def _disclosure(self, rule, conv, folded) -> list[Finding]:
        agent_idx = [i for i, t in enumerate(conv.turns) if speaker_applies(rule.speakers, t.speaker)]
        triggered_at = next((i for i in agent_idx if any(p.search(folded[i][0]) for p in rule.trigger_patterns)), None)
        if triggered_at is None:
            return []
        window = agent_idx[: rule.within_first_agent_turns] if rule.within_first_agent_turns else agent_idx
        if any(p.search(folded[i][0]) for i in window for p in rule.required_patterns):
            return []
        where = f" (checked first {rule.within_first_agent_turns} agent turns)" if rule.within_first_agent_turns else ""
        return [self._finding(rule, conv.turns[triggered_at].speaker, triggered_at, 0, 0, "", where)]

    def _require_before(self, rule, conv, folded) -> list[Finding]:
        out: list[Finding] = []
        satisfied = False
        for idx, turn in enumerate(conv.turns):
            text, imap = folded[idx]
            prereq = [m.start() for p in rule.prerequisite_patterns for m in [p.search(text)] if m]
            first_prereq = min(prereq) if prereq else None
            if speaker_applies(rule.speakers, turn.speaker) and not satisfied:
                for p in rule.action_patterns:
                    m = p.search(text)
                    if not m:
                        continue
                    # a prerequisite spoken EARLIER in the same turn ("Thank you for verifying. Your balance is...") counts
                    if first_prereq is not None and first_prereq < m.start():
                        break
                    s, e = map_span(imap, m.start(), m.end())
                    out.append(self._finding(rule, turn.speaker, idx, s, e, turn.text[s:e]))
                    break
            if first_prereq is not None:
                satisfied = True
        return out
