"""Retrieval-based unsupported-claim verification.

Method (lexical, advisory - NOT proof of hallucination):
  1. Extract agent sentences that look like verifiable claims (numbers, fees, limits, timelines...).
  2. Retrieve the best approved-reference passage by TF-IDF cosine over an inverted index.
  3. support = idf-weighted share of the claim's content terms found in that passage.
  4. Numbers (value + unit class) in the claim must appear in the retrieved passage.
Outcomes: supported (no finding) | uncertain (human review) | unsupported | contradicted (numeric mismatch).
Known limits: no paraphrase/negation understanding, only as good as the reference documents, scores
are heuristic and uncalibrated. Findings therefore route to human review instead of auto-enforcement.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from src.detection.config import GroundingConfig
from src.detection.textnorm import fold, map_span
from src.models.domain import ConversationInput, Finding
from src.models.enums import Family, Method

_STOP = frozenset(
    "a an the and or but if of to in on at for with by from as is are was were be been being it its this that "
    "these those you your we our i my me they their there here can will would should could may might do does "
    "did have has had so than then also just about into over under up down out very more most any all some "
    "such per when each".split())
_NUMBER_WORDS = {"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
                 "nine": "9", "ten": "10", "twelve": "12", "fifteen": "15", "twenty": "20", "thirty": "30",
                 "forty": "40", "fifty": "50"}
_NUM_RE = re.compile(
    r"(?P<pre>[$₹€£]|\brs\.?|\binr\b|\busd\b)?\s*(?P<val>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|per\s?cent|pct|rupees?|dollars?|usd|inr|euros?|days?|hours?|hrs?|minutes?|mins?|weeks?|months?|years?)?",
    re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z]+|\d+(?:\.\d+)?")


def _stem(token: str) -> str:
    if token.isdigit() or "." in token:
        return token
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    for suffix in ("ing", "ed"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    if len(token) > 3 and token.endswith("e"):
        token = token[:-1]
    return token


def _unit_class(raw: str | None, prefix: str | None) -> str:
    if prefix:
        return "cur"
    if not raw:
        return ""
    key = re.sub(r"\s+", "", raw.lower())
    if key == "%" or key.startswith(("percent", "percen", "pct")):
        return "pct"
    if key.startswith(("rupee", "dollar", "euro")) or key in ("usd", "inr"):
        return "cur"
    for stem, cls in (("day", "day"), ("hour", "hour"), ("hr", "hour"), ("minute", "min"), ("min", "min"),
                      ("week", "week"), ("month", "month"), ("year", "year")):
        if key.startswith(stem):
            return cls
    return ""


def _normalize_value(value: str) -> str:
    value = value.replace(",", "")
    return value.rstrip("0").rstrip(".") if "." in value else value


def extract_numbers(text: str) -> set[tuple[str, str]]:
    text = re.sub(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", lambda m: _NUMBER_WORDS[m.group(1).lower()], text, flags=re.IGNORECASE)
    text = re.sub(r"\bper\s+cent\b", "percent", text, flags=re.IGNORECASE)
    return {(_normalize_value(m.group("val")), _unit_class(m.group("unit"), m.group("pre")))
            for m in _NUM_RE.finditer(text)}


def content_tokens(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN_RE.findall(text.lower()) if t not in _STOP and not t[0].isdigit()]


def _numbers_supported(claim: set[tuple[str, str]], passage: set[tuple[str, str]]) -> bool:
    return all(any(v == pv and (u == pu or not u or not pu) for pv, pu in passage) for v, u in claim)


class _Span:
    """Minimal match-like object (start/end/group) for a clause."""

    def __init__(self, start: int, end: int, text: str):
        self._start, self._end, self._text = start, end, text

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end

    def group(self, _: int = 0) -> str:
        return self._text


class GroundingDetector:
    name = "grounding"

    def __init__(self, config: GroundingConfig):
        self.config = config
        self._tf: list[Counter[str]] = []
        self._numbers: list[set[tuple[str, str]]] = []
        self._inverted: dict[str, list[int]] = defaultdict(list)
        for i, passage in enumerate(config.passages):
            tf = Counter(content_tokens(passage.text))
            self._tf.append(tf)
            self._numbers.append(extract_numbers(passage.text))
            for token in tf:
                self._inverted[token].append(i)
        n = max(len(config.passages), 1)
        self._idf = {t: math.log((n + 1) / (len(ids) + 1)) + 1.0 for t, ids in self._inverted.items()}
        self._oov_idf = math.log(n + 1) + 1.0
        self._norms = [math.sqrt(sum(((1 + math.log(c)) * self._idf[t]) ** 2 for t, c in tf.items())) or 1.0 for tf in self._tf]

    # -- retrieval ------------------------------------------------------------------
    def retrieve(self, claim: str) -> tuple[int, float, float] | None:
        """Return (passage_index, cosine, coverage) of the best passage, or None if no overlap at all."""
        tokens = content_tokens(claim)
        if not tokens or not self.config.passages:
            return None
        q = Counter(tokens)
        weights = {t: (1 + math.log(c)) * self._idf.get(t, self._oov_idf) for t, c in q.items()}
        q_norm = math.sqrt(sum(w * w for w in weights.values())) or 1.0
        scores: dict[int, float] = defaultdict(float)
        for t, w in weights.items():
            for pid in self._inverted.get(t, ()):
                scores[pid] += w * (1 + math.log(self._tf[pid][t])) * self._idf[t]
        if not scores:
            return None
        best = max(scores, key=lambda pid: (scores[pid] / (q_norm * self._norms[pid]), -pid))
        cosine = scores[best] / (q_norm * self._norms[best])
        total = sum(self._idf.get(t, self._oov_idf) for t in q)
        covered = sum(self._idf.get(t, self._oov_idf) for t in q if t in self._tf[best])
        return best, cosine, (covered / total if total else 0.0)

    # -- detection ---------------------------------------------------------------------
    def _is_claim(self, sentence: str) -> bool:
        if sentence.rstrip().endswith("?"):
            return False
        if any(p.search(sentence) for p in self.config.exempt_patterns):
            return False
        return any(p.search(sentence) for p in self.config.claim_patterns)

    @staticmethod
    def _clauses(text: str):
        """Split into sentences, then into clauses at ', ' / ';' / ' and ' / ' but ' so that compound
        sentences ("costs 200 rupees and arrives in 7 days") are verified fact-by-fact."""
        for sentence in re.finditer(r"(?:[^.!?\n]|(?<=\d)\.(?=\d))+[.!?]?", text):
            for clause in re.finditer(r"(?:(?!\s(?:and|but)\s|,\s|;).)+", sentence.group(0), re.DOTALL):
                yield _Span(sentence.start() + clause.start(), sentence.start() + clause.end(), clause.group(0))

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        cfg = self.config
        out: list[Finding] = []
        for idx, turn in enumerate(conversation.turns):
            if turn.speaker not in ("agent", "unknown"):
                continue
            text, imap = fold(turn.text)
            for m in self._clauses(text):
                sentence = m.group(0).strip()
                if not sentence or not self._is_claim(sentence):
                    continue
                if len(content_tokens(sentence)) < cfg.min_content_tokens:
                    continue
                s, e = map_span(imap, m.start(), m.end())
                hit = self.retrieve(sentence)
                claim_numbers = extract_numbers(sentence)
                if hit is None:
                    pid, cosine, coverage = -1, 0.0, 0.0
                else:
                    pid, cosine, coverage = hit
                passage = cfg.passages[pid] if pid >= 0 else None
                ref = f"{passage.doc_id}#{passage.index}" if passage else "none"
                detail = f"best reference {ref}, term coverage {coverage:.2f}, cosine {cosine:.2f}"
                numbers_ok = pid < 0 or _numbers_supported(claim_numbers, self._numbers[pid])
                if coverage >= cfg.supported_min_coverage and numbers_ok:
                    continue  # supported
                if coverage >= cfg.uncertain_min_coverage and not numbers_ok:
                    severity, penal, review, conf, label = "high", True, True, min(1.0, 0.5 + coverage / 2), \
                        "Claim conflicts with approved reference (numeric mismatch)"
                elif coverage < cfg.uncertain_min_coverage:
                    severity, penal, review, conf, label = "medium", True, True, round(1.0 - coverage, 4), \
                        "Claim not supported by any approved reference"
                else:
                    severity, penal, review, conf, label = "low", False, True, round(1.0 - coverage, 4), \
                        "Claim only partially supported; human verification advised"
                out.append(Finding(
                    rule_id="GRD-CLAIM", family=Family.GROUNDING.value, category="unsupported_claim",
                    severity=severity, speaker=turn.speaker, turn_index=idx, start=s, end=e,
                    explanation=f"{label} ({detail}). Lexical retrieval check - advisory, not proof of hallucination.",
                    method=Method.RETRIEVAL_HEURISTIC.value, confidence=conf, mandatory=False,
                    penalized=penal, requires_review=review, evidence=turn.text[s:e].strip()[:200]))
        return out
