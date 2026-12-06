"""Loading + strict validation of the YAML rule configuration.

Invalid configuration fails fast with ConfigError (bad regex, unknown rule type, critical PII type
without a masking policy, nonsensical thresholds...) so a typo can never silently disable a rule.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.models.enums import SEVERITY_RANK
from src.utils.canonical import sha256_hex

_FLAGS = re.IGNORECASE | re.UNICODE
RULE_TYPES = {"forbidden_phrase", "disclosure_required", "require_before"}
VALIDATORS = {None, "luhn", "verhoeff", "iban"}
MASK_MODES = {"full", "last4"}


class ConfigError(ValueError):
    pass


def _compile(pattern: Any, where: str, case_sensitive: bool = False) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError(f"{where}: pattern must be a non-empty string")
    try:
        return re.compile(pattern, re.UNICODE if case_sensitive else _FLAGS)
    except re.error as exc:
        raise ConfigError(f"{where}: invalid regex {pattern!r}: {exc}") from exc


def _compile_list(items: Any, where: str) -> tuple[re.Pattern[str], ...]:
    if items is None:
        return ()
    if not isinstance(items, list):
        raise ConfigError(f"{where}: expected a list of patterns")
    return tuple(_compile(p, where) for p in items)


def _severity(value: Any, where: str) -> str:
    if value not in SEVERITY_RANK:
        raise ConfigError(f"{where}: severity must be one of {sorted(SEVERITY_RANK)}, got {value!r}")
    return value


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


# ---------------------------------------------------------------- policies
@dataclass(frozen=True)
class PolicyRule:
    id: str
    type: str
    category: str
    severity: str
    explanation: str
    family: str = "policy"
    mandatory: bool = False
    penalized: bool = True
    requires_review: bool = False
    speakers: tuple[str, ...] = ("agent",)
    patterns: tuple[re.Pattern[str], ...] = ()
    exclude_patterns: tuple[re.Pattern[str], ...] = ()
    trigger_patterns: tuple[re.Pattern[str], ...] = ()
    required_patterns: tuple[re.Pattern[str], ...] = ()
    action_patterns: tuple[re.Pattern[str], ...] = ()
    prerequisite_patterns: tuple[re.Pattern[str], ...] = ()
    channels: tuple[str, ...] | None = None
    within_first_agent_turns: int | None = None


@dataclass(frozen=True)
class PolicyConfig:
    version: str
    rules: tuple[PolicyRule, ...]
    heuristics: dict[str, float]


def parse_policy_config(data: dict[str, Any]) -> PolicyConfig:
    rules: list[PolicyRule] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("rules") or []):
        rid = raw.get("id") if isinstance(raw, dict) else None
        where = f"policies.rules[{i}] ({rid})"
        if not rid or rid in seen:
            raise ConfigError(f"{where}: missing or duplicate rule id")
        seen.add(rid)
        rtype = raw.get("type")
        if rtype not in RULE_TYPES:
            raise ConfigError(f"{where}: type must be one of {sorted(RULE_TYPES)}")
        needs = {
            "forbidden_phrase": ("patterns",),
            "disclosure_required": ("trigger_patterns", "required_patterns"),
            "require_before": ("action_patterns", "prerequisite_patterns"),
        }[rtype]
        compiled = {k: _compile_list(raw.get(k), f"{where}.{k}") for k in (
            "patterns", "exclude_patterns", "trigger_patterns", "required_patterns",
            "action_patterns", "prerequisite_patterns")}
        for key in needs:
            if not compiled[key]:
                raise ConfigError(f"{where}: {rtype} rules require non-empty '{key}'")
        if not raw.get("category") or not raw.get("explanation"):
            raise ConfigError(f"{where}: 'category' and 'explanation' are required")
        speakers = tuple(raw.get("speakers") or ["agent"])
        if not set(speakers) <= {"agent", "customer", "system"}:
            raise ConfigError(f"{where}: speakers must be a subset of agent/customer/system")
        first = raw.get("within_first_agent_turns")
        if first is not None and (not isinstance(first, int) or first < 1):
            raise ConfigError(f"{where}: within_first_agent_turns must be a positive integer")
        rules.append(PolicyRule(
            id=rid, type=rtype, category=str(raw["category"]), severity=_severity(raw.get("severity"), where),
            explanation=str(raw["explanation"]), family=str(raw.get("family", "policy")),
            mandatory=bool(raw.get("mandatory", False)), penalized=bool(raw.get("penalized", True)),
            requires_review=bool(raw.get("requires_review", False)), speakers=speakers,
            channels=tuple(raw["channels"]) if raw.get("channels") else None,
            within_first_agent_turns=first, **compiled))
    heur = {"agent_repetition_threshold": 3, "min_repeat_chars": 15, "max_unknown_speaker_ratio": 0.5}
    heur.update(data.get("heuristics") or {})
    return PolicyConfig(version=str(data.get("version", "0")), rules=tuple(rules), heuristics=heur)


# ---------------------------------------------------------------- PII
@dataclass(frozen=True)
class PiiTypeConfig:
    name: str
    regex: re.Pattern[str]
    validator: str | None
    severity: str
    critical: bool
    mask: str
    group: int = 0
    spoken_lengths: tuple[int, ...] = ()
    spoken_validator: str | None = None
    spoken_pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class PiiConfig:
    version: str
    types: tuple[PiiTypeConfig, ...]
    violation_speakers: tuple[str, ...]
    spoken_min_words: int


def parse_pii_config(data: dict[str, Any]) -> PiiConfig:
    types: list[PiiTypeConfig] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("types") or []):
        name = raw.get("name") if isinstance(raw, dict) else None
        where = f"pii.types[{i}] ({name})"
        if not name or name in seen:
            raise ConfigError(f"{where}: missing or duplicate name")
        seen.add(name)
        validator = raw.get("validator")
        if validator not in VALIDATORS:
            raise ConfigError(f"{where}: unknown validator {validator!r}")
        critical = bool(raw.get("critical", False))
        mask = raw.get("mask", "full")
        if mask not in MASK_MODES:
            raise ConfigError(f"{where}: mask must be one of {sorted(MASK_MODES)} (critical PII can never be left unmasked)")
        regex = _compile(raw.get("pattern"), where, bool(raw.get("case_sensitive", False)))
        group = int(raw.get("group", 0))
        if group > regex.groups:
            raise ConfigError(f"{where}: group {group} not present in pattern")
        spoken = raw.get("spoken") or {}
        s_validator = spoken.get("validator")
        if s_validator not in VALIDATORS:
            raise ConfigError(f"{where}: unknown spoken validator {s_validator!r}")
        types.append(PiiTypeConfig(
            name=name, regex=regex, validator=validator, severity=_severity(raw.get("severity"), where),
            critical=critical, mask=mask, group=group,
            spoken_lengths=tuple(int(n) for n in spoken.get("lengths", [])), spoken_validator=s_validator,
            spoken_pattern=re.compile(spoken["pattern"]) if spoken.get("pattern") else None))
    if not types:
        raise ConfigError("pii: at least one type is required")
    return PiiConfig(
        version=str(data.get("version", "0")), types=tuple(types),
        violation_speakers=tuple(data.get("violation_speakers") or ["agent", "unknown"]),
        spoken_min_words=int(data.get("spoken_min_words", 9)))


# ---------------------------------------------------------------- toxicity
@dataclass(frozen=True)
class ToxicityRule:
    id: str
    category: str
    severity: str
    explanation: str
    regex: re.Pattern[str]


@dataclass(frozen=True)
class ToxicityConfig:
    version: str
    rules: tuple[ToxicityRule, ...]
    customer_penalized: bool
    customer_review_min_severity: str


def parse_toxicity_config(data: dict[str, Any]) -> ToxicityConfig:
    rules: list[ToxicityRule] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("rules") or []):
        rid = raw.get("id") if isinstance(raw, dict) else None
        where = f"toxicity.rules[{i}] ({rid})"
        if not rid or rid in seen:
            raise ConfigError(f"{where}: missing or duplicate rule id")
        seen.add(rid)
        alternatives: list[str] = []
        for word in raw.get("words") or []:
            alternatives.append(r"\s+".join(re.escape(w) for w in str(word).lower().split()))
        parts = [f"\\b(?:{'|'.join(alternatives)})\\b"] if alternatives else []
        for p in raw.get("patterns") or []:
            _compile(p, where)
            parts.append(f"(?:{p})")
        if not parts:
            raise ConfigError(f"{where}: needs 'words' or 'patterns'")
        rules.append(ToxicityRule(
            id=rid, category=str(raw.get("category", "toxicity")), severity=_severity(raw.get("severity"), where),
            explanation=str(raw.get("explanation", rid)), regex=_compile("|".join(parts), where)))
    origin = data.get("customer_origin") or {}
    return ToxicityConfig(
        version=str(data.get("version", "0")), rules=tuple(rules),
        customer_penalized=bool(origin.get("penalized", False)),
        customer_review_min_severity=_severity(origin.get("review_min_severity", "high"), "toxicity.customer_origin"))


# ---------------------------------------------------------------- grounding
@dataclass(frozen=True)
class Passage:
    doc_id: str
    index: int
    text: str


@dataclass(frozen=True)
class GroundingConfig:
    version: str
    supported_min_coverage: float
    uncertain_min_coverage: float
    min_content_tokens: int
    claim_patterns: tuple[re.Pattern[str], ...]
    exempt_patterns: tuple[re.Pattern[str], ...]
    passages: tuple[Passage, ...]


def load_passages(knowledge_dir: Path) -> tuple[Passage, ...]:
    passages: list[Passage] = []
    for path in sorted(knowledge_dir.glob("*.md")) + sorted(knowledge_dir.glob("*.txt")):
        idx = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip().lstrip("-*").strip()
            if not line or line.startswith("#"):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                if sentence.strip():
                    passages.append(Passage(path.stem, idx, sentence.strip()))
                    idx += 1
    return tuple(passages)


def parse_grounding_config(data: dict[str, Any], knowledge_dir: Path) -> GroundingConfig:
    th = data.get("thresholds") or {}
    supported = float(th.get("supported_min_coverage", 0.6))
    uncertain = float(th.get("uncertain_min_coverage", 0.35))
    if not (0.0 <= uncertain <= supported <= 1.0):
        raise ConfigError("grounding: require 0 <= uncertain_min_coverage <= supported_min_coverage <= 1")
    return GroundingConfig(
        version=str(data.get("version", "0")), supported_min_coverage=supported, uncertain_min_coverage=uncertain,
        min_content_tokens=int(th.get("min_content_tokens", 2)),
        claim_patterns=_compile_list(data.get("claim_patterns"), "grounding.claim_patterns"),
        exempt_patterns=_compile_list(data.get("exempt_patterns"), "grounding.exempt_patterns"),
        passages=load_passages(knowledge_dir))


# ---------------------------------------------------------------- scoring
@dataclass(frozen=True)
class ScoringConfig:
    version: str
    severity_penalty: dict[str, float]
    category_weight: dict[str, float]
    repeat_factor: float
    compliant_min: float
    review_min: float
    mandatory_score_cap: float
    max_findings_per_rule: int
    actions: dict[str, list[str]]
    status_actions: dict[str, list[str]]


def _nonneg(value: Any, where: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: must be a number") from exc
    if not math.isfinite(number) or number < 0:
        raise ConfigError(f"{where}: must be a finite number >= 0")
    return number


def parse_scoring_config(data: dict[str, Any]) -> ScoringConfig:
    penalties = {k: _nonneg(v, f"scoring.severity_penalty.{k}") for k, v in (data.get("severity_penalty") or {}).items()}
    missing = set(SEVERITY_RANK) - set(penalties)
    if missing:
        raise ConfigError(f"scoring.severity_penalty missing {sorted(missing)}")
    th = data.get("thresholds") or {}
    compliant, review = _nonneg(th.get("compliant_min", 80), "thresholds.compliant_min"), _nonneg(th.get("review_min", 50), "thresholds.review_min")
    cap = _nonneg(th.get("mandatory_score_cap", 49), "thresholds.mandatory_score_cap")
    if not (review <= compliant <= 100) or cap >= compliant:
        raise ConfigError("scoring: require review_min <= compliant_min <= 100 and mandatory_score_cap < compliant_min")
    return ScoringConfig(
        version=str(data.get("version", "0")), severity_penalty=penalties,
        category_weight={k: _nonneg(v, f"scoring.category_weight.{k}") for k, v in (data.get("category_weight") or {}).items()},
        repeat_factor=min(1.0, _nonneg(data.get("repeat_factor", 0.5), "scoring.repeat_factor")),
        compliant_min=compliant, review_min=review, mandatory_score_cap=cap,
        max_findings_per_rule=int(_nonneg((data.get("limits") or {}).get("max_findings_per_rule", 20), "limits.max_findings_per_rule")) or 1,
        actions={k: list(v) for k, v in (data.get("actions") or {}).items()},
        status_actions={k: list(v) for k, v in (data.get("status_actions") or {}).items()})


# ---------------------------------------------------------------- bundle
@dataclass(frozen=True)
class RuleBundle:
    policy: PolicyConfig
    pii: PiiConfig
    toxicity: ToxicityConfig
    grounding: GroundingConfig
    scoring: ScoringConfig
    config_hash: str
    version: str = field(default="")


def load_bundle(config_dir: str | Path) -> RuleBundle:
    root = Path(config_dir)
    if not root.is_dir():
        raise ConfigError(f"config directory not found: {root}")
    digest_parts: list[str] = []
    for path in sorted(list(root.glob("*.yaml")) + list((root / "knowledge").glob("*"))):
        if path.is_file():
            digest_parts.append(path.name + sha256_hex(path.read_text(encoding="utf-8")))
    config_hash = sha256_hex("".join(digest_parts))[:12]
    policy = parse_policy_config(_load_yaml(root / "policies.yaml"))
    pii = parse_pii_config(_load_yaml(root / "pii.yaml"))
    tox = parse_toxicity_config(_load_yaml(root / "toxicity.yaml"))
    grounding = parse_grounding_config(_load_yaml(root / "grounding.yaml"), root / "knowledge")
    scoring = parse_scoring_config(_load_yaml(root / "scoring.yaml"))
    version = (f"policy@{policy.version}+pii@{pii.version}+tox@{tox.version}"
               f"+grounding@{grounding.version}+scoring@{scoring.version}+cfg:{config_hash}")
    return RuleBundle(policy, pii, tox, grounding, scoring, config_hash, version)
