import csv
import io
from workroom.exports import campaign


def test_dangerous_cells_export_as_plain_text():
    item = dict(profile=dict(name="  =1+2", source="https://github.com/x", handle="x"),
                research="notes", draft="+test\nnext")
    result = campaign(dict(outcome={"drafts": [item]}, decision={"reviewer": "Jo"}))
    headers, row = csv.reader(io.StringIO(result.body.decode("utf-8-sig")))
    assert row[0] == "'  =1+2" and row[4] == "'+test\nnext" and row[-1] == "Unsent"
