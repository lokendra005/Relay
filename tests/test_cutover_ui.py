"""Exercise the actual CSV chooser, evidence packet and human review."""
import socket
import threading
import time

from workspace_login import browser_login
import pytest
import uvicorn

from cutover.app import WEB, create_app

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def review_server(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(tmp_path), log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(5)


def test_review_flow(review_server, tmp_path):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except pw.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        pg = browser.new_page()
        browser_login(pg, review_server, tmp_path)
        pg.set_default_timeout(4500)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(review_server + "/cutover")
        pg.wait_for_selector('#pilot h2[data-moment-mounted="1"]', state="attached")
        pg.evaluate("document.fonts.ready")
        for link in pg.locator("#links a").all():
            target = link.get_attribute("href")
            title = pg.inner_text(f"main section{target} h2")
            assert link.inner_text().lower() in title.lower()
        for link in pg.locator(".files a").all():
            with pg.expect_download() as example:
                link.click()
            assert example.value.path().read_bytes() == (WEB / link.get_attribute("href")).read_bytes()
        for target in ("demo", "new"):
            links = pg.locator(f'main a[href="/review#{target}"]')
            assert links.count() == 2
            assert links.first.inner_text() == links.last.inner_text()
            assert links.first.get_attribute("class") == links.last.get_attribute("class")
        pg.wait_for_selector("html.m-enter-done", state="attached")
        for width in (1440, 1024, 820, 768, 390, 320):
            pg.set_viewport_size({"width":width, "height":844 if width == 390 else 900})
            if width >= 768:
                assert abs(pg.locator(".intro").bounding_box()["y"] -
                           pg.locator(".stage").bounding_box()["y"]) < 2
            if width == 390:
                assert pg.locator(".hero").bounding_box()["height"] <= 844
                intro = pg.locator(".intro").bounding_box()
                assert pg.locator(".stage").bounding_box()["y"] >= intro["y"] + intro["height"] + 39
            assert pg.evaluate("document.body.scrollWidth") == width
        pg.click("#menu")
        pg.click("a[href='#rehearsal']")
        assert not pg.locator("#links").is_visible()
        pg.click(".runs details:nth-of-type(2) summary")
        pg.wait_for_selector(".legend strong:has-text('1 exception')")
        assert pg.locator(".matrix .issue").count() == 1
        pg.click(".runs details:nth-of-type(3) summary")
        pg.wait_for_selector(".legend strong:has-text('All 64 verified')")
        pg.set_viewport_size({"width":1440, "height":900})
        pg.click('[data-view="expected"]')
        assert pg.locator(".aligned .right").is_visible()
        assert "INV-1042 to Aster Tools" in pg.locator("#flow").get_attribute("aria-label")
        pg.click('[data-view="actual"]')
        assert "2 invoices" in pg.inner_text(".result")
        assert "INV-1042 to Aster Services" in pg.locator("#flow").get_attribute("aria-label")
        with pg.expect_download() as sample:
            pg.click(".text-link")
        assert sample.value.suggested_filename == "KaryaTrail-sample-run-2.zip"
        pg.click(".hero a[href='/review#demo']")
        pg.wait_for_selector(".diagram")
        for width in (1440, 1024, 768, 390):
            pg.set_viewport_size({"width":width, "height":900})
            assert pg.evaluate("document.body.scrollWidth") == width
        pg.click(".diagram")
        pg.click("[data-action=related]")
        assert pg.inner_text("#dialog-title") == "INV-1043"
        pg.keyboard.press("Escape")
        pg.click("[data-action=next]")
        pg.click("tbody tr:has-text('Due date') button")
        assert pg.locator(".delta span").nth(1).inner_text() == "1 new issue"
        assert "2027-01-28 → 2027-02-28" in pg.inner_text("dialog")
        pg.keyboard.press("Escape")
        pg.click("[data-action=next]")
        pg.wait_for_selector("text=Checks passed")
        pg.click(".home")
        pg.click("#pilot a[href='/review#new']")
        pg.fill("#expected-count", "4")
        pg.fill("#company", "ACME <West>")
        for key, name in [("source","source"), ("approved","approved"), ("target","import")]:
            pg.set_input_files("#"+key, WEB / "examples" / (name+".csv"))
            pg.wait_for_selector(f"#{key} + a")
        pw.expect(pg.locator(".mapping")).to_have_count(3)
        pg.click("button[type=submit]")
        pg.wait_for_selector("#problem:has-text('3 distinct IDs')")
        pg.fill("#expected-count", "3")
        pg.click("button[type=submit]")
        pg.wait_for_selector("h1:has-text('ACME <West>')")
        pg.set_viewport_size({"width":1440,"height":900})
        pg.select_option("#filter", label="Open")
        assert pg.locator("tbody tr").count() == 2
        pg.fill("#search", "1042")
        assert pg.locator("tbody tr").count() == 1
        pg.click("[data-tab='1']")
        assert "₹60,000" in pg.inner_text("tbody")
        with pg.expect_download() as download:
            pg.click("a[download]")
        assert download.value.suggested_filename.endswith("run-1.zip")
        pg.click("[data-action=next]")
        pg.set_input_files("#target", WEB / "examples/corrected.csv")
        pg.wait_for_selector(".mapping")
        pg.click("button[type=submit]")
        pg.click("[data-action=approve]")
        assert pg.input_value("#reviewer") == "reviewer@example.org"
        pg.check("form input[type=checkbox]")
        pg.click("button[type=submit]")
        pg.wait_for_selector("text=Reviewed by reviewer@example.org")
        pg.goto(review_server + "/cutover")
        pg.click(".hero a[href='/review#demo']")
        pg.wait_for_selector("text=Example data")
        assert "ACME" not in pg.content()
        pg.reload()
        pg.wait_for_selector("text=Example data")
        pg.click(".home")
        pg.click(".workspace")
        pg.wait_for_selector("text=Reviewed by reviewer@example.org")
        pg.reload()
        pg.wait_for_selector("text=Reviewed by reviewer@example.org")
        pg.select_option("#run", "1")
        pg.wait_for_selector("text=Historical")
        pg.click("[data-action=next]")
        pg.wait_for_selector("text=Reviewed by reviewer@example.org")
        pg.click("[data-tab='2']")
        pg.click("[data-action=delete]")
        pg.click("button[type=submit]")
        pg.wait_for_selector("text=Example data")
        assert not errors
        browser.close()
