import pytest
from workroom.columns import totals


def test_exact_signed_total():
    assert totals('item,total\n"shipping, fees",0.10\ncredit,-0.02\nmaterial,0.22', "total") == {
        "column": "total", "rows": 3, "sum": "0.30", "minimum": "-0.02", "maximum": "0.22"}


@pytest.mark.parametrize("text", ["a,a\n1,2", "a\nNaN", "a\n=9", "a\n5,6", "a\n", 'a\n"5', "b\n2"])
def test_unclear_data_fails_closed(text):
    with pytest.raises(ValueError):
        totals(text, "a")


def test_no_invented_currency_or_missing_total():
    from workroom.columns import check_summary
    calc = {"sum": "1250.00"}
    assert check_summary("$1,250", calc, "Sum these amounts")
    assert not check_summary("₹1,250.0", calc, "Sum INR amounts")
    assert check_summary("Total is 1,210", calc, "Totals")


@pytest.mark.parametrize("text", [
    "The sum is INR 90,000.00. Old amount was 38,250.25",
    "INR −38250.25", "Total: -₹38,250.25", "Case #38250.25 costs nothing",
    "Subtotal: 38,250.25", "Total: 38,250.25%.", "Total: 38,250.25 million",
    "Total: 3,8250.25", "Total: 38250.2501", "Total: 38,250.25e2",
    "Total: 38250.25. Sum is 30.", "Net total: 39250.50 - 1 = 38250.25",
    "Total: 39250.50 - 1000.25 = 50.00", "Total: 38250.25 CAD", "Total is $38,250.25",
])
def test_wrong_or_unrelated_amount_cannot_pass(text):
    from workroom.columns import check_summary
    assert check_summary(text, {"sum": "38250.25"}, "Amounts in INR")


@pytest.mark.parametrize(("text", "expected"), [
    ("The sum is INR 38,250.25.", "38250.25"),
    ("**Total:** ₹38,250.250", "38250.25"),
    ("Net total: 39250.50 - 1000.25 = 38250.25", "38250.25"),
    ("Invoice subtotal: 39250.50\nCredit: -1000.25\nNet total: 38250.25 INR", "38250.25"),
    ("INR −38,250.25", "-38250.25"), ("Total: -₹1,23,456.75", "-123456.75"),
    ("Total +1,234,567.89", "1234567.89"), ("Total: 0.00", "0"),
])
def test_signed_amounts_grouping_and_equations(text, expected):
    from workroom.columns import check_summary
    assert not check_summary(text, {"sum": expected}, "Amounts in INR")


@pytest.fixture
def finance():
    inputs = dict(context="net\n39250.50\n-1000.25", total_column="net", brief="Calculate the total in INR",
                  assignments=[{}, {}], memory_ids=[])
    outcome = dict(calculation=totals(inputs["context"], "net"), summary="Total: 38250.25 INR",
                   agents=[dict(answer="Total: ₹38,250.25"), dict(answer="Total: 38250.25")])
    return dict(channel="general", brief=inputs["brief"], inputs=inputs, outcome=outcome, steps=[])


def test_release_checks_outgoing_title_and_body_independently(finance):
    from workroom.columns import release_issues
    valid = "Total: INR 38,250.25."
    assert not release_issues(finance, valid, "Invoice reconciliation")
    assert release_issues(finance, "See the attachment.", valid)
    assert release_issues(finance, valid, "Sum is INR 90,000.")
    assert release_issues(finance, valid, "Total: USD 38250.25")
    assert release_issues(finance, "Total: INR −38,250.25", "Invoice reconciliation")


@pytest.mark.parametrize("change", ["csv", "stored", "answer", "agents", "summary", "invalid"])
def test_preflight_recomputes_totals_without_knuten_decisions(finance, change):
    from fastapi import HTTPException
    from workroom.routes import preflight
    assert preflight(finance) == []
    outcome = finance["outcome"]
    if change == "csv":
        finance["inputs"]["context"] = "net\n8000"
    elif change == "stored":
        outcome["calculation"]["rows"] = 1
    elif change == "answer":
        outcome["agents"][0]["answer"] = "Total: 90,000.00"
    elif change == "agents":
        outcome["agents"].pop()
    elif change == "summary":
        outcome["summary"] = "Total: 90,000.00. Old amount was 38,250.25."
    else:
        finance["inputs"]["context"] = "net\nnot-a-number"
    with pytest.raises(HTTPException) as err:
        preflight(finance)
    assert err.value.status_code == 409
