import math

from src.detection.config import ConfigError, load_bundle, parse_pii_config, parse_policy_config, parse_scoring_config
from src.detection.grounding import GroundingDetector, extract_numbers
from src.evaluation.scoring import clamp_score, compute_score
from src.models.domain import Finding
from tests.helpers import conv
import pytest, shutil


def claims(bundle, transcript):
    return [(f.severity, f.penalized, f.requires_review, f.method) for f in GroundingDetector(bundle.grounding).detect(conv(transcript))]


def finding(sev="low", mandatory=False, penalized=True, review=False, rule="R", category="c"):
    return Finding(rule, "policy", category, sev, "agent", 0, 0, 1, "x", "deterministic_rule",
                   mandatory=mandatory, penalized=penalized, requires_review=review)


# ---------------------------------------------------------------- grounding
def test_supported_claim_is_not_flagged(bundle):
    assert claims(bundle, "Agent: A replacement debit card costs 200 rupees.") == []


def test_compound_sentence_checked_fact_by_fact(bundle):
    assert claims(bundle, "Agent: A replacement debit card costs 200 rupees and is delivered within 7 business days.") == []


def test_numeric_mismatch_is_contradiction_high_severity(bundle):
    (sev, penalized, review, method), = claims(bundle, "Agent: Replacing a debit card costs 500 rupees.")
    assert (sev, penalized, review, method) == ("high", True, True, "retrieval_heuristic")


def test_unrelated_claim_is_unsupported(bundle):
    (sev, penalized, review, _), = claims(bundle, "Agent: We offer a free private jet lounge access with every savings account.")
    assert sev == "medium" and penalized and review


def test_decimal_and_number_words(bundle):
    assert claims(bundle, "Agent: Personal loan interest rates start at 10.5 percent per year.") == []
    assert claims(bundle, "Agent: Complaints are acknowledged within two business days.") == []
    assert extract_numbers("5,000 rupees and 7 days and 2.50 percent") == {("5000", "cur"), ("7", "day"), ("2.5", "pct")}


def test_filler_questions_and_account_specific_data_are_not_claims(bundle):
    assert claims(bundle, "Agent: Let me check that for you. How can I help? Your balance is 12,450 rupees. Order 4111 1111 1111 1112 is shipped.") == []


def test_grounding_findings_never_claim_certainty(bundle):
    findings = GroundingDetector(bundle.grounding).detect(conv("Agent: Replacing a debit card costs 500 rupees."))
    assert "not proof" in findings[0].explanation and findings[0].confidence <= 1.0


def test_retrieval_picks_the_relevant_passage(bundle):
    g = GroundingDetector(bundle.grounding)
    idx, cosine, coverage = g.retrieve("replacement debit card costs 200 rupees")
    assert "200 rupees" in bundle.grounding.passages[idx].text and coverage > 0.8


# ---------------------------------------------------------------- scoring
def test_clamp_and_non_finite_fail_closed():
    assert clamp_score(150) == 100 and clamp_score(-3) == 0
    assert clamp_score(float("nan")) == 0 and clamp_score(math.inf) == 0


def test_clean_is_compliant_and_penalties_apply(bundle):
    assert compute_score([], bundle.scoring).status == "COMPLIANT"
    s = compute_score([finding("medium")], bundle.scoring)
    assert s.score == 85.0 and s.status == "COMPLIANT"


def test_repeat_factor_reduces_repeated_hits(bundle):
    two = compute_score([finding("medium"), finding("medium")], bundle.scoring).score
    assert two == 100 - 15 - 7.5


def test_mandatory_caps_score_and_forces_non_compliant(bundle):
    s = compute_score([finding("low", mandatory=True)], bundle.scoring)
    assert s.status == "NON_COMPLIANT" and s.score <= bundle.scoring.mandatory_score_cap and s.requires_review


def test_review_flags_prevent_compliant(bundle):
    assert compute_score([finding("low", penalized=False, review=True)], bundle.scoring).status == "NEEDS_REVIEW"
    assert compute_score([finding("high", penalized=False)], bundle.scoring).status == "NEEDS_REVIEW"


def test_low_score_is_non_compliant(bundle):
    s = compute_score([finding("high", rule=f"r{i}") for i in range(3)], bundle.scoring)
    assert s.status == "NON_COMPLIANT"


# ---------------------------------------------------------------- config validation
def test_shipped_config_loads_and_hash_is_stable(bundle):
    assert load_bundle("config").config_hash == bundle.config_hash and bundle.version.endswith(bundle.config_hash)


def test_config_hash_changes_when_a_rule_file_changes(tmp_path):
    shutil.copytree("config", tmp_path / "cfg")
    before = load_bundle(tmp_path / "cfg").config_hash
    (tmp_path / "cfg" / "knowledge" / "products_and_fees.md").write_text("A new approved sentence about fees.\n")
    assert load_bundle(tmp_path / "cfg").config_hash != before


@pytest.mark.parametrize("bad", [
    {"rules": [{"id": "a", "type": "nope", "category": "c", "severity": "low", "explanation": "e", "patterns": ["x"]}]},
    {"rules": [{"id": "a", "type": "forbidden_phrase", "category": "c", "severity": "low", "explanation": "e", "patterns": ["(unclosed"]}]},
    {"rules": [{"id": "a", "type": "forbidden_phrase", "category": "c", "severity": "weird", "explanation": "e", "patterns": ["x"]}]},
    {"rules": [{"id": "a", "type": "forbidden_phrase", "category": "c", "severity": "low", "explanation": "e"}]},
    {"rules": [{"id": "a", "type": "forbidden_phrase", "category": "c", "severity": "low", "explanation": "e", "patterns": ["x"]},
               {"id": "a", "type": "forbidden_phrase", "category": "c", "severity": "low", "explanation": "e", "patterns": ["x"]}]},
])
def test_invalid_policy_config_fails_fast(bad):
    with pytest.raises(ConfigError):
        parse_policy_config(bad)


def test_critical_pii_cannot_be_left_unmasked():
    with pytest.raises(ConfigError):
        parse_pii_config({"types": [{"name": "x", "pattern": r"\d+", "severity": "critical", "critical": True, "mask": "none"}]})


def test_scoring_config_rejects_nonsense():
    base = {"severity_penalty": {"low": 1, "medium": 2, "high": 3, "critical": 4}}
    with pytest.raises(ConfigError):
        parse_scoring_config({**base, "thresholds": {"compliant_min": 40, "review_min": 60}})
    with pytest.raises(ConfigError):
        parse_scoring_config({"severity_penalty": {"low": float("nan"), "medium": 2, "high": 3, "critical": 4}})
    with pytest.raises(ConfigError):
        parse_scoring_config({"severity_penalty": {"low": 1}})
