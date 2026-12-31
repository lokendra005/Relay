"""Rehearse one draft in an isolated Tryton company. This adapter never confirms orders."""
import json
import os
import sys
import tempfile
from decimal import Decimal
from functools import partial


def rehearse(order, directory):
    os.environ.update(DB_NAME=":memory:", TRYTOND_DATABASE__URI="sqlite://", TRYTOND_DATABASE__PATH=directory)
    from proteus import Model
    from trytond.tests.tools import activate_modules
    from trytond.modules.company.tests.tools import create_company
    from trytond.modules.account.tests.tools import create_chart

    activate_modules("purchase", partial(create_company, currency="INR"), create_chart)
    supplier = Model.get("party.party")(name=order["name"])
    supplier.save()
    Purchase = Model.get("purchase.purchase")
    po = Purchase()
    po.party = supplier
    po.reference = order["vendor"]
    line = po.lines.new()
    line.description = order["brief"]
    line.quantity = 1
    line.unit_price = Decimal(order["amount"]) / 100
    po.save()
    saved, = Purchase.find([("id", "=", po.id)])
    return dict(id=saved.id, state=saved.state, name=saved.party.name, vendor=saved.reference,
                amount=int(saved.total_amount * 100), currency=saved.currency.code)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(rehearse(json.load(sys.stdin), folder)))
