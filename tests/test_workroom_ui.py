"""Exercise the real desktop app with isolated connections and a deterministic local worker."""
from uuid import uuid4

from workspace_login import browser_login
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
        browser_login(pg, review_server, tmp_path)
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


def test_buyer_example_exclusions_and_approval(page, tmp_path, monkeypatch):
    (tmp_path / "suppliers.csv").write_text(
        "vendor,name,purchasing\nV01,Aster Tools,yes\nV02,Aster Services,no\nV03,Harbor Supply,yes\n")
    monkeypatch.setattr("workroom.model.generate", lambda *a: "Confirm availability.")
    page.click('[href="#procurement"]')
    page.click("#example")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    assert "Purchasing not authorized" in page.inner_text("#result")
    assert "Late delivery" in page.inner_text("#result")
    assert not page.locator('a[href$="/purchase"]').count()
    assert page.input_value("[name=reviewer]") == "reviewer@example.org"
    page.click('[value="yes"]')
    with page.expect_download() as download:
        page.click('a[href$="/purchase"]')
    import json
    data = json.loads(download.value.path().read_bytes())
    assert data["status"] == "draft" and data["supplier"] == "V01"
    page.reload()
    page.get_by_text("Approved by reviewer@example.org").wait_for()
    form = page.locator(".proposal")
    assert form.locator("[name=kind]").input_value() == "slack"
    assert form.locator("[name=target]").input_value() == ""
    assert form.locator("[name=title]").is_disabled()
    assert form.locator("[name=body]").input_value() == (
        "Source 15 calibrated tool kits for assembly.\n"
        "Recommend Aster Tools (V01) at ₹45,000.00 with delivery in 6 days.\n"
        "Budget ₹50,000.00 · ₹5,000.00 remaining\n"
        "No order placed or funds reserved."
    )


@pytest.mark.parametrize("approve", [False, True])
def test_sales_draft_requires_approval_before_export_or_delivery(page, monkeypatch, approve):
    unsafe = '<img src=x onerror="alert(1)">'
    monkeypatch.setattr("workroom.github.organization", lambda name: {
        "name": unsafe, "handle": name, "description": "Test", "source": "https://github.com/" + name})
    monkeypatch.setattr("workroom.model.generate", lambda *args: "How does onboarding work?")
    page.click('[href="#sales"]')
    page.wait_for_selector("[name=accounts]")
    page.fill('[name=brief]', "We build team tools.")
    page.fill('[name=accounts]', "Acme, acme")
    page.click('#compose [type=submit]')
    page.wait_for_selector("#decision form")
    assert page.locator('#result article').count() == 1
    assert unsafe in page.inner_text('#result')
    assert not page.locator('#result img').count()
    assert page.input_value("[name=reviewer]") == "reviewer@example.org"
    assert not page.locator('.proposal,a[href$="/prospects"],a[href$="/emails"]').count()
    if not approve:
        page.click('[value="no"]')
        page.wait_for_selector('.state.rejected')
        assert not page.locator('.proposal,a[href$="/prospects"],a[href$="/emails"]').count()
        return
    page.click('[value="yes"]')
    form = page.locator(".proposal")
    assert form.locator("[name=kind]").input_value() == "gmail_draft"
    assert form.locator("[name=target]").input_value() == ""
    assert form.locator("[name=body]").input_value() == page.inner_text("#result .copy")


def test_numeric_draft_can_be_checked_against_the_original_handoff(page, monkeypatch):
    monkeypatch.setattr("workroom.teams.generate", lambda *args, **kwargs: "Allocate 9 units.")
    source = '6 units available. <img src=x onerror="alert(1)">'
    page.fill("[name=brief]", "Check the supplier allocation")
    page.fill("[name=context]", source)
    page.click("#add")
    page.fill(".role", "Planner")
    page.fill(".task", "Check the units")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    page.get_by_text("Compare with the original handoff", exact=True).click()
    assert source in page.inner_text("#result")
    assert "Agent calculations can be wrong" in page.inner_text("#result")
    assert not page.locator("#result img").count()
    assert page.get_by_text("Reassign this task", exact=True).count() == 1
