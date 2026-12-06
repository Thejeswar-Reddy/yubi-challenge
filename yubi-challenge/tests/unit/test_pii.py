from src.detection.pii import PiiDetector, iban_valid, luhn_valid, verhoeff_valid
from src.detection.pii import _D, _P
from tests.helpers import conv


def detector(bundle):
    return PiiDetector(bundle.pii)


def types(bundle, text):
    return [t.name for t, *_ in detector(bundle).scan(text)]


def verhoeff_append(body: str) -> str:
    inv, c = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9], 0
    for i, ch in enumerate(reversed(body)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return body + str(inv[c])


def test_luhn_known_vectors():
    assert luhn_valid("4111111111111111")
    assert luhn_valid("5500005555555559")
    assert not luhn_valid("4111111111111112")
    assert not luhn_valid("0000000000000000")  # all-same digits rejected
    assert not luhn_valid("411111111111")      # too short


def test_verhoeff_reference_vector_and_roundtrip():
    assert verhoeff_append("236") == "2363"   # published Verhoeff example
    valid = verhoeff_append("23456789012")
    assert verhoeff_valid(valid)
    assert not verhoeff_valid(valid[:-1] + str((int(valid[-1]) + 1) % 10))


def test_iban_validation():
    assert iban_valid("GB82 WEST 1234 5698 7654 32")
    assert not iban_valid("GB82 WEST 1234 5698 7654 33")


def test_card_detected_and_masked_last4_only(bundle):
    d = detector(bundle)
    masked = d.mask_text("my card is 4111 1111 1111 1111 thanks")
    assert "4111 1111 1111 1111" not in masked and "****1111" in masked


def test_luhn_invalid_number_is_not_a_card(bundle):
    assert "credit_card" not in types(bundle, "order 4111 1111 1111 1112 shipped")


def test_aadhaar_requires_valid_verhoeff(bundle):
    good = verhoeff_append("23456789012")
    assert "aadhaar" in types(bundle, f"id {good[:4]} {good[4:8]} {good[8:]}")
    bad = good[:-1] + str((int(good[-1]) + 3) % 10)
    assert "aadhaar" not in types(bundle, f"id {bad[:4]} {bad[4:8]} {bad[8:]}")


def test_email_phone_ssn_pan(bundle):
    found = types(bundle, "mail a.b+c@example.co.in, call +91 98765 43210, ssn 123-45-6789, pan ABCDE1234F")
    assert set(found) == {"email", "phone_india", "us_ssn", "pan_india"}


def test_invalid_ssn_patterns_rejected(bundle):
    assert "us_ssn" not in types(bundle, "000-12-3456 666-12-3456 900-12-3456 123-00-4567 123-45-0000")


def test_context_identifiers(bundle):
    found = types(bundle, "my date of birth is 12/05/1990 and account number 123456789012")
    assert "date_of_birth" in found and "bank_account_number" in found


def test_dates_and_versions_are_not_pii(bundle):
    assert types(bundle, "On 2026-12-05 we shipped version 1.2.3.4 at 10:15, ticket 77.") == []


def test_spoken_digits_card_detected(bundle):
    spoken = "four one one one one one one one one one one one one one one one"
    assert types(bundle, f"it is {spoken} ok") == ["credit_card"]
    assert "four" not in detector(bundle).mask_text(f"it is {spoken} ok")


def test_short_spoken_numbers_are_not_pii(bundle):
    assert types(bundle, "I waited one two three four five minutes") == []


def test_fullwidth_and_zero_width_evasion(bundle):
    assert types(bundle, "４１１１ １１１１ １１１１ １１１１") == ["credit_card"]
    assert types(bundle, "4\u200b111 1111\u200b 1111 1111") == ["credit_card"]
    assert types(bundle, "٤١١١ ١١١١ ١١١١ ١١١١") == ["credit_card"]  # Arabic-Indic digits


def test_spans_point_into_original_text_after_folding(bundle):
    text = "x 4\u200b111 1111 1111 1111 y"
    (t, s, e, _), = detector(bundle).scan(text)
    assert text[s:e].replace("\u200b", "").replace(" ", "") == "4111111111111111"


def test_overlap_prefers_validated_critical_type(bundle):
    found = types(bundle, "4111 1111 1111 1111")
    assert found == ["credit_card"]  # not also a phone number


def test_speaker_attribution_agent_vs_customer(bundle):
    c = conv("Agent: your card is 4111 1111 1111 1111\nCustomer: my card is 4111 1111 1111 1111")
    analysis = detector(bundle).analyze(c)
    by_speaker = {d.speaker: d.is_violation for d in analysis.detections}
    assert by_speaker == {"agent": True, "customer": False}
    assert len(analysis.findings) == 1 and analysis.findings[0].speaker == "agent"
    assert all("4111 1111 1111 1111" not in t.text for t in analysis.masked_turns)


def test_unknown_speaker_disclosure_is_a_violation(bundle):
    c = conv("my email is a@b.com")  # unlabeled => unknown
    assert len(detector(bundle).analyze(c).findings) == 1


def test_detection_records_category_and_location(bundle):
    c = conv("Agent: mail is a@b.com")
    d = detector(bundle).analyze(c).detections[0]
    assert (d.pii_type, d.turn_index) == ("email", 0)
    assert c.turns[0].text[d.start:d.end] == "a@b.com"
