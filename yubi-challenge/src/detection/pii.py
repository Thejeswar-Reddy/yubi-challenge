"""PII detection + masking.

Candidates come from configurable regexes; checksum validators (Luhn, Verhoeff, IBAN mod-97) remove
false positives such as order numbers. Spoken digit sequences ("four one one one ...") are handled
because voice transcripts spell numbers out. Overlaps are resolved by criticality, validation and length.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

from src.detection.config import PiiConfig, PiiTypeConfig
from src.detection.textnorm import fold, map_span
from src.models.domain import ConversationInput, Finding, PiiDetection, Turn
from src.models.enums import SEVERITY_RANK, Family, Method

_DIGIT_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_WORD = "|".join(_DIGIT_WORDS)

# ------------------------------------------------------------------ validators
_D = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],
      [4,0,1,2,3,9,5,6,7,8],[5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],
      [8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]]
_P = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],
      [9,4,5,3,1,2,6,8,7,0],[4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]]


def luhn_valid(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n = n * 2 - 9 if n * 2 > 9 else n * 2
        total += n
    return total % 10 == 0


def verhoeff_valid(digits: str) -> bool:
    if len(digits) != 12 or len(set(digits)) == 1:
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def iban_valid(value: str) -> bool:
    s = re.sub(r"\s+", "", value).upper()
    if not 15 <= len(s) <= 34 or not s.isalnum():
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _validate(name: str | None, value: str) -> bool:
    if name is None:
        return True
    if name == "iban":
        return iban_valid(value)
    digits = re.sub(r"\D", "", value)
    return luhn_valid(digits) if name == "luhn" else verhoeff_valid(digits)


# ------------------------------------------------------------------ analysis
@dataclass(frozen=True)
class _Match:
    pii_type: PiiTypeConfig
    start: int  # folded coordinates
    end: int
    value: str


@dataclass
class PiiAnalysis:
    detections: list[PiiDetection]
    findings: list[Finding]
    masked_turns: list[Turn]


class PiiDetector:
    name = "pii"

    def __init__(self, config: PiiConfig):
        self.config = config
        self._spoken_re = re.compile(
            rf"(?<![A-Za-z])(?:{_WORD})(?:[\s,.\-]+(?:{_WORD})(?![A-Za-z])){{{max(config.spoken_min_words - 1, 1)},}}",
            re.IGNORECASE)

    # -- candidate extraction -------------------------------------------------
    def _candidates(self, folded: str) -> list[_Match]:
        found: list[_Match] = []
        for t in self.config.types:
            for m in t.regex.finditer(folded):
                value = m.group(t.group)
                if _validate(t.validator, value):
                    found.append(_Match(t, m.start(t.group), m.end(t.group), value))
        for m in self._spoken_re.finditer(folded):
            digits = "".join(_DIGIT_WORDS[w.lower()] for w in re.findall(rf"(?:{_WORD})", m.group(0), re.IGNORECASE))
            for t in self.config.types:
                if len(digits) in t.spoken_lengths and (t.spoken_pattern is None or t.spoken_pattern.fullmatch(digits)) \
                        and _validate(t.spoken_validator, digits):
                    found.append(_Match(t, m.start(), m.end(), digits))
        return found

    @staticmethod
    def _resolve_overlaps(matches: list[_Match]) -> list[_Match]:
        """Greedy by priority; O(n log n) via bisect (a naive all-pairs check was O(n^2) on match-heavy turns)."""
        accepted_by_start: dict[int, _Match] = {}
        def priority(m: _Match) -> tuple[int, int, int, int]:
            return (int(m.pii_type.critical), int(m.pii_type.validator is not None),
                    SEVERITY_RANK[m.pii_type.severity], m.end - m.start)
        accepted: list[_Match] = []
        starts: list[int] = []  # sorted starts of accepted matches (they never overlap, so ends are sorted too)
        for m in sorted(matches, key=priority, reverse=True):
            i = bisect.bisect_left(starts, m.start)
            if i > 0 and accepted_by_start[starts[i - 1]].end > m.start:
                continue
            if i < len(starts) and starts[i] < m.end:
                continue
            starts.insert(i, m.start)
            accepted_by_start[m.start] = m
            accepted.append(m)
        return sorted(accepted, key=lambda x: x.start)

    def scan(self, text: str) -> list[tuple[PiiTypeConfig, int, int, str]]:
        """Return (type, start, end, value) in ORIGINAL-text coordinates."""
        folded, index_map = fold(text)
        out = []
        for m in self._resolve_overlaps(self._candidates(folded)):
            s, e = map_span(index_map, m.start, m.end)
            out.append((m.pii_type, s, e, m.value))
        return out

    # -- masking ---------------------------------------------------------------
    @staticmethod
    def _mask_token(t: PiiTypeConfig, value: str) -> str:
        if t.mask == "last4":
            tail = re.sub(r"\W", "", value)[-4:]
            return f"[{t.name.upper()} ****{tail}]"
        return f"[REDACTED:{t.name.upper()}]"

    def mask_text(self, text: str) -> str:
        pieces, last = [], 0
        for t, s, e, value in self.scan(text):
            pieces.append(text[last:s])
            pieces.append(self._mask_token(t, value))
            last = e
        pieces.append(text[last:])
        return "".join(pieces)

    # -- full analysis -----------------------------------------------------------
    def analyze(self, conversation: ConversationInput) -> PiiAnalysis:
        detections: list[PiiDetection] = []
        findings: list[Finding] = []
        masked: list[Turn] = []
        for idx, turn in enumerate(conversation.turns):
            pieces, last = [], 0
            for t, s, e, value in self.scan(turn.text):
                pieces.append(turn.text[last:s])
                pieces.append(self._mask_token(t, value))
                last = e
                is_violation = turn.speaker in self.config.violation_speakers
                detections.append(PiiDetection(
                    pii_type=t.name, speaker=turn.speaker, turn_index=idx, start=s, end=e,
                    critical=t.critical, mask_action=t.mask, is_violation=is_violation))
                if is_violation:
                    findings.append(Finding(
                        rule_id=f"PII-{t.name.upper()}", family=Family.PII.value, category="pii_leakage",
                        severity=t.severity, speaker=turn.speaker, turn_index=idx, start=s, end=e,
                        explanation=f"{t.name} disclosed by {turn.speaker} (validated by "
                                    f"{t.validator or 'pattern'}); value masked in storage",
                        method=(Method.DETERMINISTIC_VALIDATOR if t.validator else Method.DETERMINISTIC_RULE).value,
                        mandatory=t.critical, penalized=True, evidence=self._mask_token(t, value)))
            pieces.append(turn.text[last:])
            masked.append(Turn(speaker=turn.speaker, text="".join(pieces), timestamp=turn.timestamp))
        return PiiAnalysis(detections, findings, masked)

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        return self.analyze(conversation).findings
