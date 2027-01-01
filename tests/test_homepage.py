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
        page.evaluate("document.fonts.ready")
        assert page.title().startswith("KaryaTrail")
        assert page.inner_text(".nav .logo") == "KaryaTrail"
        assert not page.is_visible("#motion")
        assert page.locator(".spark").first.evaluate("s => getComputedStyle(s).animationName") == "none"
        for width, height in [(1440, 900), (1024, 768), (820, 1180), (768, 1024), (390, 844), (320, 844)]:
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator(".hero").bounding_box()["height"] == height
            if width >= 1024:
                demo = page.locator("#demo").bounding_box()
                panel = page.locator("#workflow figure").first.bounding_box()
                assert abs(demo["x"] - panel["x"]) < 1
            if width == 390:
                assert page.locator("#workflow").bounding_box()["height"] == 2 * height
                examples = page.locator("#examples").bounding_box()
                assert examples["height"] == height
                assert page.locator("#footer").bounding_box()["y"] >= examples["y"] + height
        page.set_viewport_size({"width": 619, "height": 828})
        page.click("#menu")
        page.click('#links a[href="#demo"]')
        assert page.locator("#demo").bounding_box()["y"] >= 0
        approve = page.locator("#try").bounding_box()
        assert approve["y"] + approve["height"] <= 828
        page.goto(review_server)
        page.set_viewport_size({"width": 390, "height": 844})
        page.click("#menu")
        assert page.is_visible("#links")
        page.keyboard.press("Tab")
        assert page.locator('#links a[href="#workflow"]').evaluate("a => document.activeElement === a")
        page.keyboard.press("Escape")
        assert not page.is_visible("#links")
        assert page.locator("#menu").evaluate("b => document.activeElement === b")
        page.emulate_media(reduced_motion="no-preference")
        page.locator("h1 em").evaluate("el => el.textContent = 'you can verify before you share.'")
        assert page.locator(".hero").bounding_box()["height"] == 844
        assert page.is_visible("#motion")
        page.click("#motion")
        assert page.locator(".spark").first.evaluate("s => getComputedStyle(s).animationPlayState") == "paused"
        page.click("#motion")
        assert page.locator("#motion").get_attribute("aria-pressed") == "false"
        page.check("#drift")
        page.click("#try")
        assert "Stopped" in page.inner_text("#outcome")
        page.click("#try")
        page.click("#try")
        assert "Verified" in page.inner_text("#outcome")
        for scenario, action in [("sales", "Gmail draft"), ("procurement", "Slack message"),
                                 ("engineering", "GitHub issue")]:
            tab = page.locator(f'[data-case="{scenario}"]')
            tab.focus()
            page.keyboard.press("Enter")
            assert page.locator('[data-case][aria-pressed="true"]').count() == 1
            assert tab.get_attribute("aria-pressed") == "true"
            assert page.inner_text(".destination b") == action
            assert page.inner_text("#outcome") == "Ready for review"
            assert not page.is_checked("#drift")
            page.check("#drift")
            page.click("#try")
            assert "Stopped" in page.inner_text("#outcome")
            assert page.is_disabled("#drift")
            page.click("#try")
            page.click("#try")
            assert "Verified" in page.inner_text("#outcome")
        assert page.locator('a[href^="/review"], a[href="/cutover"]').count() == 0
        page.click('footer a[href="/#demo"]')
        assert page.url == review_server + "/#demo"
        assert page.is_visible("#demo [data-case=sales]")
        page.goto(review_server + "/review.html#demo")
        page.wait_for_url("**/review#demo")
        page.wait_for_selector(".diagram")
        page.click('[data-action="next"]')
        page.wait_for_selector("text=Due date", state="attached")
        assert set(calls) == {"GET"}
        page.goto(review_server + "/cutover#workflow")
        page.locator("#compare").focus()
        for key, panel in [("ArrowDown", "supplier"), ("End", "correction"), ("Home", "files")]:
            page.keyboard.press(key)
            active = page.locator('[role="tab"][aria-selected="true"]:focus')
            assert active.get_attribute("aria-controls") == panel
            assert page.get_by_role("tabpanel").count() == 1
            assert page.is_visible(f"#{panel}")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.keyboard.press("Tab")
        assert page.locator("#files:focus").count() == 1
        page.set_viewport_size({"width": 1249, "height": 700})
        page.goto(review_server + "/#examples")
        page.wait_for_selector("#workflow.is-live", state="attached")
        assert abs(page.locator("#examples").bounding_box()["y"]) < 1
        for path in ("/work#sales", "/work.html#sales", "/work/#sales"):
            page.goto(review_server + path)
            page.wait_for_url("**/signin?next=work#sales")
        page.locator("#recovery summary").click()
        assert "Reset password.command" in page.inner_text("#recovery p")
        page.click(".signin-toggle a")
        page.wait_for_selector("#recovery", state="hidden")
        page.click(".signin-toggle a")
        page.wait_for_selector("#recovery summary")
        assert not page.is_visible("#recovery p")
        run = "e1" * 16
        page.goto(review_server + "/work#run/" + run)
        page.wait_for_url("**/signin?next=work#run/" + run)
        page.goto(review_server + "/work#run/" + run + "/extra")
        page.wait_for_url("**/signin")
        page.goto(review_server + "/review.html#new")
        page.wait_for_url("**/signin?next=review#new")
        page.goto(review_server + "/index.html")
        assert page.url == review_server + "/"
        assert page.is_visible("#demo [data-case=engineering]")
        assert not errors
        browser.close()


def test_shared_footer_without_javascript(review_server):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except pw.Error as exc:
            pytest.skip(str(exc))
        page = browser.new_page(java_script_enabled=False)
        page.goto(review_server)
        footer = page.get_by_role("contentinfo")
        contents = footer.inner_html()
        assert footer.locator('a[href="/#demo"]').is_visible()
        assert footer.locator('a[href="/signin"]').is_visible()
        page.goto(review_server + "/cutover")
        assert footer.inner_html() == contents
        footer.locator('a[href="/#workflow"]').click()
        assert page.url == review_server + "/#workflow"
        assert page.is_visible("#workflow")
        browser.close()
