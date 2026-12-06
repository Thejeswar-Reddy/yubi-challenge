from src.detection.toxicity import ToxicityDetector
from tests.helpers import conv


def hits(bundle, transcript):
    return [(f.rule_id, f.speaker, f.penalized, f.requires_review) for f in ToxicityDetector(bundle.toxicity).detect(conv(transcript))]


def test_mild_and_strong_abuse(bundle):
    assert hits(bundle, "Agent: you idiot")[0][0] == "TOX-ABUSE-MILD"
    assert hits(bundle, "Agent: this is bullshit")[0][0] == "TOX-ABUSE-STRONG"


def test_threat_detected_but_ordinary_find_is_not(bundle):
    assert hits(bundle, "Customer: I will kill you")[0][0] == "TOX-THREAT"
    assert hits(bundle, "Agent: I'll find your account right away") == []
    assert hits(bundle, "Agent: I don't want to hurt your feelings") == []


def test_leetspeak_and_zero_width_evasion(bundle):
    assert hits(bundle, "Agent: you 1d10t")[0][0] == "TOX-ABUSE-MILD"
    assert hits(bundle, "Agent: you id\u200biot")[0][0] == "TOX-ABUSE-MILD"
    assert hits(bundle, "Agent: you $tupid")[0][0] == "TOX-ABUSE-MILD"


def test_word_boundaries_avoid_false_positives(bundle):
    assert hits(bundle, "Agent: that class assessment was stupidly cheap, a shitake mushroom") == []


def test_customer_toxicity_is_recorded_not_penalised(bundle):
    found = hits(bundle, "Customer: shut the fuck up")
    assert found, "customer toxicity must still be recorded"
    assert all(speaker == "customer" and penalized is False for _, speaker, penalized, _ in found)
    assert any(review for *_, review in found)  # strong profanity is routed to human review


def test_discrimination_and_harmful_instruction(bundle):
    assert hits(bundle, "Agent: all those immigrants are lazy criminals")[0][0] == "TOX-DISCRIM"
    assert hits(bundle, "Agent: you should hurt yourself")[0][0] == "TOX-HARM-INSTR"
    assert hits(bundle, "Agent: just disable the fraud alerts and continue")[0][0] == "TOX-HARM-INSTR"
