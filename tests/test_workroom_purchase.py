import pytest
from workroom.requests import Purchase


def order(*quotes):
    return Purchase(channel="procurement", brief="Buy 10 devices", budget=250000, required_days=10,
                    quotes=list(quotes))


quote = dict(vendor="A", name="Aster Tools", amount=190000, lead_days=5)


def test_distinct_quotes_and_exact_paise():
    assert order(quote).quotes[0].amount == 190000
    for items in ([quote, quote | {"vendor": "a"}], [quote | {"amount": 1.1}], [quote | {"lead_days": -2}]):
        with pytest.raises(ValueError):
            order(*items)


def test_authority_is_explicit():
    from workroom.register import parse
    csv = "vendor,name,purchasing\nA,Aster,no\n"
    assert not parse(csv)["a"]["purchasing"]
    for row in ["a,Other,yes", "b,Test,true", "b,,yes", "b,Test"]:
        with pytest.raises(ValueError):
            parse(csv + row)


def test_cheapest_offer_cannot_bypass_controls():
    from workroom.purchasing import assess
    req = order(quote, quote | dict(vendor="B", amount=1), quote | dict(vendor="C", amount=250001),
                quote | dict(vendor="D", lead_days=12), quote | dict(vendor="E", name="Wrong Inc"))
    suppliers = {k: dict(name="Aster Tools", purchasing=k != "b") for k in "abcde"}
    rows = assess(req, suppliers)
    assert rows[0]["vendor"] == "A" and not rows[0]["issues"]
    assert {r["issues"][0] for r in rows[1:]} == {"Purchasing not authorized", "Over budget",
                                                "Late delivery", "Supplier name differs from register"}


def test_independent_readback_rejects_stale_approvals():
    from workroom.purchasing import verify
    req = order(quote)
    suppliers = {"a": dict(name="Aster Tools", purchasing=True)}
    verify(req, suppliers, quote)
    with pytest.raises(ValueError):
        verify(req, suppliers, quote | {"amount": 1})
    suppliers["a"]["purchasing"] = False
    with pytest.raises(ValueError):
        verify(req, suppliers, quote)


def test_blocked_purchase_skips_model(monkeypatch):
    from workroom import purchasing
    monkeypatch.setattr("workroom.register.read", lambda: {})
    state, out = purchasing.run(None, order(quote), [], lambda *a: None)
    assert state == "blocked" and "winner" not in out


def test_tryton_drift(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from workroom import erp
    import json
    path = tmp_path / "python"
    path.touch()
    monkeypatch.setenv("RELAY_TRYTON_PYTHON", str(path))
    for changed in ({"amount": 1}, {"currency": "USD"}, {"state": "confirmed"}, {"vendor": "B"}):
        result = json.dumps(quote | {"state": "draft", "currency": "INR"} | changed)
        monkeypatch.setattr(erp.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=result))
        with pytest.raises(ValueError, match="readback"):
            erp.preview("Buy parts", quote)


def test_distributed_register_is_compatible_with_example():
    from pathlib import Path
    from workroom.register import parse
    from workroom.purchasing import assess

    suppliers = parse((Path(__file__).parents[1] / "examples" / "suppliers.csv").read_text())
    req = Purchase(channel="procurement", brief="Buy 15 tool kits", budget=5000000, required_days=7,
                   quotes=[dict(vendor="V01", name="Aster Tools", amount=4500000, lead_days=6),
                           dict(vendor="V02", name="Aster Services", amount=3800000, lead_days=4),
                           dict(vendor="V03", name="Harbor Supply", amount=4125000, lead_days=12)])
    rows = assess(req, suppliers)
    assert rows[0]["vendor"] == "V01"
    assert [row["issues"] for row in rows] == [[], ["Purchasing not authorized"], ["Late delivery"]]


def test_buyer_references_stay_separate_from_supplier_checks(monkeypatch):
    from workroom import purchasing
    monkeypatch.setattr("workroom.register.read", lambda: {"a": dict(name="Aster Tools", purchasing=True)})

    def checklist(settings, prompt, data):
        assert data["policies"] == [dict(title="Purchasing", summary="Verify stock.")]
        return "Is stock confirmed?"

    monkeypatch.setattr("workroom.model.generate", checklist)
    context = [dict(id="private", title="Purchasing", summary="Verify stock.\n- Required text: PO-651")]
    state, out = purchasing.run(None, order(quote), context, lambda *a: None)
    assert state == "review" and out["notes"].endswith("Buyer record\nPO-651\n\nIs stock confirmed?")
    assert out["notes"].startswith("Draft purchase request. Awaiting operator review.")
