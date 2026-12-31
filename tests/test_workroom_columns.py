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
