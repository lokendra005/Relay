from test_cutover_ui import pw, review_server
import pytest


def test_signed_out_walkthrough(review_server):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except pw.Error as exc:
            pytest.skip(str(exc))
        page = browser.new_page(reduced_motion="reduce")
        errors = []
        calls = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda request: calls.append(request.method))
        page.goto(review_server)
        page.set_default_timeout(5000)
        for width in (1440, 1024, 768, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not page.is_visible("#motion")
        page.check("#drift")
        page.click("#try")
        assert "Stopped" in page.inner_text("#outcome")
        page.click("#try")
        page.click("#try")
        assert "Verified" in page.inner_text("#outcome")
        page.click('a[href="/review#demo"]')
        page.wait_for_selector(".diagram")
        page.click('[data-action="next"]')
        page.wait_for_selector("text=Due date", state="attached")
        assert set(calls) == {"GET"}
        page.goto(review_server + "/work#sales")
        page.wait_for_url("**/signin?next=work#sales")
        assert not errors
        browser.close()
