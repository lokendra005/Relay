"""Run the local app and Chromium against the same synthetic APIs as the protocol tests."""
import json

import pytest

from test_actions import provider
from test_workroom_ui import page, review_server


def prepare(page, kind, target):
    page.fill("[name=brief]", "Prepare the order update")
    page.fill("[name=context]", "Order 103 arrived on Friday.")
    page.click("#add")
    page.fill(".role", "Support")
    page.fill(".task", "Draft an update for the buyer")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    assert not page.locator(".proposal").count()
    page.click('#decision [value="yes"]')

    form = page.locator(".proposal")
    form.locator("[name=kind]").select_option(kind)
    form.locator("[name=target]").fill(target)
    title = form.locator("[name=title]")
    if kind == "slack":
        assert title.is_disabled()
    else:
        title.fill("Dispatch <b>103</b>")
    body = 'Delivered & signed.\n<img src=x onerror="alert(1)"> <!channel>'
    form.locator("[name=body]").fill(body)
    form.locator("[type=submit]").click()
    receipt = page.locator(".receipt")
    receipt.locator(".execute").wait_for()
    assert receipt.locator("pre").text_content() == body
    assert not receipt.locator("img, summary b").count()
    assert target in receipt.inner_text()
    return receipt


@pytest.mark.parametrize("kind,target,endpoint,identifier", [
    ("slack", "C12345", "/api/chat.postMessage", "123.123"),
    ("gmail_draft", "buyer@example.org", "/gmail/v1/users/me/drafts", "q-9"),
    ("gmail_send", "buyer@example.org", "/gmail/v1/users/me/messages/send", "q-9"),
    ("github", "team/repo", "/repos/team/repo/issues", "7"),
])
def test_owner_must_confirm_exact_preview_before_verified_delivery(page, provider, kind, target, endpoint, identifier):
    if kind in ("slack", "gmail_draft"):
        page.set_viewport_size({"width": 390, "height": 844})
    receipt = prepare(page, kind, target)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not provider.writes
    execute = receipt.locator(".execute")
    prompts = []

    def cancel(dialog):
        prompts.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", cancel)
    execute.click()
    assert target in prompts[0] and not provider.writes
    assert receipt.locator(".state").text_content() == "preview"
    assert "1 awaiting approval" in page.inner_text("#decision")
    page.once("dialog", lambda dialog: dialog.accept())
    execute.click()
    verified = receipt.get_by_text("Verified receipt · " + identifier, exact=True)
    verified.wait_for()
    assert "Approved by reviewer@example.org" in receipt.inner_text()
    assert "1 verified" in page.inner_text("#decision")
    with page.expect_download() as download:
        page.click('a[href$="/evidence"]')
    evidence = json.loads(download.value.path().read_bytes())
    assert evidence["delivery"] == {"verified": 1}
    assert evidence["actions"][0]["receipt"]["id"] == identifier
    assert evidence["actions"][0]["approved_by"] == evidence["decision"]["reviewer"]
    assert not execute.count()
    page.reload()
    verified.wait_for()
    assert not execute.count()
    page.evaluate("location.hash='monitor'")
    page.wait_for_selector("#overview .run")
    assert "1 verified" in page.inner_text("#overview .run")
    assert page.inner_text("#overview .approved") == "Approved"
    assert [path for path, _ in provider.writes] == [endpoint]


def test_timeout_survives_reload_without_retry_button(page, provider):
    receipt = prepare(page, "slack", "C12345")
    page.click("#monitor")
    page.wait_for_selector("#overview .run")
    assert page.text_content("#overview h3").startswith("Ready for review")
    assert "1 awaiting approval" in page.inner_text("#overview .run")
    page.click("#overview .run")
    provider.failure = "timeout"
    page.once("dialog", lambda dialog: dialog.accept())
    receipt.locator(".execute").click()
    warning = receipt.get_by_role("alert")
    warning.wait_for()
    page.reload()
    warning.wait_for()
    assert receipt.locator(".state").text_content() == "uncertain"
    assert "secret" not in warning.inner_text()
    assert not receipt.locator(".execute").count()
    page.click("#monitor")
    page.wait_for_selector("#overview .run")
    assert page.text_content("#overview h3").startswith("Needs attention")
    assert "1 uncertain" in page.inner_text("#overview .blocked")
    assert "Check the destination" in page.inner_text("#overview .blocked")
    assert len(provider.writes) == 1


def test_github_owner_can_recheck_after_reload_without_another_post(page, provider):
    receipt = prepare(page, "github", "team/repo")
    provider.readback = None
    page.once("dialog", lambda dialog: dialog.accept())
    receipt.locator(".execute").click()
    receipt.get_by_role("alert").wait_for()
    page.reload()
    provider.readback = {}
    receipt.get_by_role("button", name="Recheck receipt without resending").click()
    receipt.get_by_text("Verified receipt · 7", exact=True).wait_for()
    assert not receipt.locator("button").count()
    assert [path for path, _ in provider.writes] == ["/repos/team/repo/issues"]
