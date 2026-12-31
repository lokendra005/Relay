"""Exercise the real desktop app with isolated connections and a deterministic local worker."""
from uuid import uuid4

import pytest
from test_cutover_ui import pw, review_server

from workroom.settings import Settings


@pytest.fixture
def page(tmp_path, monkeypatch, review_server):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path))
    Settings(workspace=uuid4(), sales=uuid4(), procurement=uuid4(), general=uuid4(),
             token="isolated", model_key="isolated").save()
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: [])
    monkeypatch.setattr("workroom.teams.generate", lambda *a, **kw: "Awaiting dispatch.")
    with pw.sync_playwright() as pl:
        try:
            browser = pl.chromium.launch()
        except pw.Error as exc:
            pytest.skip(str(exc))
        pg = browser.new_page()
        pg.route("**/api/work/services", lambda route: route.fulfill(json={"knuten": True, "model": "test"}))
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.set_default_timeout(6500)
        pg.goto(review_server + "/work")
        pg.wait_for_selector("#plan")
        yield pg
        browser.close()
        assert not errors


def test_mobile_delegation_and_revision(page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.fill("[name=brief]", "Prepare a handoff")
    page.fill("[name=context]", "Order 103 arrived on Friday.")
    page.click("#add")
    page.fill(".role", "Support")
    page.fill(".task", "Draft an update")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    page.locator("#result details summary").first.click()
    page.get_by_text("Reassign this task").click()
    page.wait_for_selector(".person")
    assert page.input_value(".role") == "Support"
    assert "Order 103" in page.input_value("[name=context]")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#menu")
    page.click("#monitor")
    page.fill("#search", "handoff")
    assert page.locator("#overview .run").count() == 1
