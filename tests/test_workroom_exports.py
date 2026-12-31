import csv
import io
from workroom.exports import campaign


def test_dangerous_cells_export_as_plain_text():
    item = dict(profile=dict(name="  =1+2", source="https://github.com/x", handle="x"),
                research="notes", draft="+test\nnext")
    result = campaign(dict(outcome={"drafts": [item]}, decision={"reviewer": "Jo"}))
    headers, row = csv.reader(io.StringIO(result.body.decode("utf-8-sig")))
    assert row[0] == "'  =1+2" and row[4] == "'+test\nnext" and row[-1] == "Unsent"


def test_mail_archive_is_not_addressed():
    from email import message_from_bytes
    from zipfile import ZipFile
    from workroom.exports import email_drafts
    result = email_drafts(dict(outcome={"drafts": [dict(profile={"handle": "team"}, draft="Hi team")]}))
    message = message_from_bytes(ZipFile(io.BytesIO(result.body)).read("team.eml"))
    assert message["X-Unsent"] == "1" and message["To"] is None


def test_clean_deliverable_excludes_internal_notes():
    from workroom.exports import deliverable
    response = deliverable({"id": "test", "outcome": {"summary": "Final work", "agents": ["Internal"]}})
    assert response.body == b"Final work"
