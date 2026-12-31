"""Literal prohibitions and prose separation do not need a model or a live workspace."""
import pytest

from workroom.requirements import forbidden_text, guidance, missing_text, prose_rules, required_text, violations


def test_split_selected_decisions_without_losing_prose_or_reordering_rules():
    decisions = [
        {"summary": "Use case reference K-218 in the reply. Warranty issues require a technician review. "
                    "Do not promise compensation. Never mention ticket ID INT-44.\n"
                    "- Required text: technician review\n- Forbidden text: internal only"},
        {"summary": "Do not promise compensation. Please do not share int-44. Always include PO-7.\n"
                    "Must include: a.b (test)\nFORBIDDEN TEXT: INTERNAL ONLY\nVerify coverage first."},
    ]
    assert required_text(decisions) == ["K-218", "technician review", "PO-7", "a.b (test)"]
    assert forbidden_text(decisions) == ["INT-44", "internal only"]
    assert prose_rules(decisions) == [
        "Warranty issues require a technician review.", "Do not promise compensation.", "Verify coverage first.",
    ]


def test_negative_references_are_explicit_and_complete():
    prose = ["Background on INT-44.", "If asked, never share INT-44.", "Do not offer a refund.",
             "Never mention missing case numbers.", "Do not use 30 days.", "Never use old-code.",
             "Do not disclose K-218 to the vendor.", "Include ticket ID OPS-22 in the subject."]
    decisions = [{"title": "Never disclose K-218.", "summary": " ".join(prose)}]
    assert not required_text(decisions) and not forbidden_text(decisions)
    assert prose_rules(decisions) == prose


@pytest.mark.parametrize("text", ["k-218", "Ｋ－２１８", "K‑218", "K–218", "K−218", "K-\u200b218"])
def test_prohibitions_normalize_typography_but_positive_checks_stay_exact(text):
    assert violations(f"Case ({text}).", ["K-218"]) == ["K-218"]
    assert missing_text(text, ["K-218"]) == ["K-218"]


def test_forbidden_literal_matches_normalized_whitespace_and_escaped_metacharacters():
    blocked = ["Café plan (A+B)", "Straße 4"]
    assert violations("STRASSE 4. CAFE\u0301 \n plan\u00a0(A+B).", blocked) == blocked
    assert violations("Café plan AAAB. Straße 42.", blocked) == []


def test_similar_but_distinct_references_are_allowed():
    disallowed = forbidden_text([{"summary": "Do not disclose case k-218 in the email."}])
    assert disallowed == ["k-218"]
    assert violations("K-2180, AK-218, K-218-A, K-218.1, K-218/B, K-218_old", disallowed) == []
    assert violations("K-218.", disallowed) == disallowed


@pytest.mark.parametrize("rule", ["Forbidden text: k–218", "Never disclose K-218."])
def test_conflicting_decisions_are_rejected_by_each_entry_point(rule):
    decisions = [{"summary": rule}, {"summary": "Required text: Case K-218"}]
    for parse in (required_text, forbidden_text, prose_rules):
        with pytest.raises(ValueError, match="both require and prohibit"):
            parse(decisions)


@pytest.mark.parametrize("value", [" ", "\t", "x" * 161, "x\x00y", "x\u200by"])
def test_malformed_prohibitions_are_rejected(value):
    with pytest.raises(ValueError):
        forbidden_text([{"summary": "- Forbidden text: " + value}])


def test_separating_literal_lines_keeps_prose_and_does_not_mutate_source():
    decision = {"id": "private", "title": "Return policy",
                "summary": "Forbidden text: confidential\n- Must include: RET-77\nVerify eligibility."}
    assert guidance([decision], separate_literals=True) == [
        {"title": "Return policy", "summary": "Verify eligibility."}]
    assert forbidden_text([decision]) == ["confidential"]
