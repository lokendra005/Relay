"""Exercise the real desktop app with isolated connections and a deterministic local worker."""
from contextlib import nullcontext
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


def test_team_channels_examples_decisions_exports_and_activity(page, monkeypatch):
    from workroom.channels import STARTERS
    actions = dict(engineering="github", support="gmail_draft", finance="slack", operations="slack",
                   marketing="gmail_draft", product="slack", people="gmail_draft")
    assert page.locator("#channels a").count() == 10

    def memories(_, channel):
        return [dict(id=channel, title=channel, summary="Required text: " + channel.upper() + "-101")]

    def answer(_, instruction, packet, *args):
        ref = ", ".join(packet["required_text"])
        if "verified_calculation" in packet:
            return f"{ref}. Total: {packet['verified_calculation']['sum']} INR."
        return f"Case {ref}. A technician will review it."

    monkeypatch.setattr("workroom.knuten.memories", memories)
    monkeypatch.setattr("workroom.teams.generate", answer)
    for item in STARTERS:
        channel, example = item["channel"], item["example"]
        page.click(f'#channels [href="#{channel}"]')
        page.wait_for_selector(f'#channels [href="#{channel}"][aria-current=true]')
        page.click("#example")
        assert page.input_value("[name=context]") == example["context"]
        assert page.input_value("[name=total_column]") == example["total_column"]
        assert page.input_value("[name=must_include]").splitlines() == example.get("must_include", [])
        assert page.input_value("[name=order]") == example["mode"]
        assert page.locator(".provider").evaluate_all("xs => xs.map(x => x.value)") == ["local", "local"]
        page.click(".knowledge summary")
        page.check(f'[name=memory][value="{channel}"]')
        page.click("#compose [type=submit]")
        page.wait_for_selector("#decision form")
        assert channel.upper() + "-101" in page.locator(".decisions code").all_inner_texts()
        assert page.get_attribute(".back", "href") == "#" + channel
        page.click('#decision [value="yes"]')
        page.wait_for_selector(".proposal")
        assert page.input_value(".proposal [name=kind]") == actions[channel]
        assert page.input_value(".proposal [name=target]") == ""
        with page.expect_download() as download:
            page.click('a[href$="/deliverable"]')
        assert channel.upper() + "-101" in download.value.path().read_text()

    page.click("#monitor")
    page.select_option("#scope", "people")
    page.fill("#search", "People Ops")
    assert page.locator("#overview .run").count() == 1
    assert page.get_attribute(".launch a", "href") == "#people"
    page.click("#overview .run")
    page.get_by_text("Edit handoff", exact=True).click()
    page.wait_for_selector(".person")
    assert "#people/edit/" in page.url and page.is_checked('[value="people"]')
    assert page.input_value("[name=must_include]").splitlines() == example.get("must_include", [])
    page.goto(page.url.replace("#people/edit/", "#support/edit/"))
    page.get_by_text("Open the original channel", exact=False).wait_for()
    assert page.input_value("[name=context]") == "" and page.locator("#compose form[inert]").count()


def test_busy_channel_cannot_hide_another_channels_history_or_approved_work(page, tmp_path):
    from workroom.journal import Journal

    journal = Journal(tmp_path)
    key = journal.create("support", "Warranty case", {})
    journal.start(key)
    journal.finish(key, "review", {"summary": "Technician review for K-218."})
    journal.decide(key, True, "Reviewer", "")
    with journal.db() as db:
        db.executemany("""INSERT INTO jobs (id,channel,brief,status,created,inputs)
                       VALUES (?, 'operations', 'Inventory', 'approved', '2099-01-01', '{}')""",
                       [(uuid4().hex,) for _ in range(200)])
    page.click('#channels [href="#support"]')
    page.wait_for_selector(f'#page .run[href="#run/{key}"]')
    select = page.get_by_label("Pass in a previously approved deliverable")
    select.select_option(key)
    pw.expect(select.locator("option")).to_have_count(2)
    pw.expect(page.locator("[name=context]")).to_have_value(f"Approved run {key}\nTechnician review for K-218.")
    page.click("#monitor")
    page.select_option("#scope", "support")
    pw.expect(page.locator("#overview .run")).to_have_count(1)
    assert page.get_attribute("#overview .run", "href") == "#run/" + key


def test_people_example_replacement_and_plan_use_channel_and_selection(page, monkeypatch):
    page.set_viewport_size({"width": 320, "height": 700})
    monkeypatch.setattr("workroom.knuten.memories", lambda *_: [dict(id="onboarding", title="Day one", summary="Confirm access")])
    monkeypatch.setattr("workroom.teams.generate", lambda *_a, **_kw: '{"assignments":[{"role":"Coach","task":"Plan introductions"}]}')
    page.click("#menu")
    page.click('[href="#people"]')
    page.wait_for_selector("#example")
    page.click(".knowledge summary")
    page.check('[value="onboarding"]')
    page.fill('[name="brief"]', "Private first-day checklist")
    page.once("dialog", lambda d: d.dismiss())
    page.click("#example")
    assert page.input_value('[name="brief"]') == "Private first-day checklist"
    page.once("dialog", lambda d: d.accept())
    page.click("#example")
    assert page.is_checked('[value="onboarding"]')
    page.once("dialog", lambda d: d.accept())
    with page.expect_request("**/api/work/plan") as planned:
        page.click("#plan")
    assert planned.value.post_data_json["channel"] == "people"
    assert planned.value.post_data_json["memory_ids"] == ["onboarding"]
    pw.expect(page.locator(".role")).to_have_count(1)
    pw.expect(page.locator(".role")).to_have_value("Coach")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_run_wording_validation_remote_disclosure_and_no_silent_submit(page, monkeypatch, review_server):
    monkeypatch.setattr("workroom.providers.available", lambda *_: ["local", "codex"])
    page.goto(page.url + "#engineering")
    page.reload()
    page.click("#example")
    wording = page.locator("[name=must_include]")
    if not wording.is_visible():
        page.get_by_text("Keep exact wording", exact=True).click()
    for invalid in ["X"*161, "\n".join(str(i) for i in range(11)), "bad\tvalue"]:
        wording.fill(invalid)
        page.click("#compose [type=submit]")
        assert "160 printable characters" in page.inner_text("#error")
    wording.fill("INC-44\n\n  v1.7  ")
    page.locator(".provider").first.select_option("codex")
    page.click("#compose [type=submit]")
    page.wait_for_selector(".handoff[open]")
    assert "INC-44\nv1.7" in page.inner_text(".handoff")
    page.get_by_text("Go back", exact=True).click()
    page.click("#compose [type=submit]")
    page.wait_for_selector(".handoff[open]")
    page.evaluate("location.hash='support'")
    page.wait_for_selector('#channels [href="#support"][aria-current=true]')
    assert not page.locator(".handoff").count()
    assert page.request.get(review_server + "/api/work/jobs").json() == []


def test_buyer_example_exclusions_and_approval(page, tmp_path, monkeypatch):
    (tmp_path / "suppliers.csv").write_text(
        "vendor,name,purchasing\nV01,Aster Tools,yes\nV02,Aster Services,no\nV03,Harbor Supply,yes\n")
    notes = "Confirm availability. Can the buyer verify an approved supplier, a valid quote and an independent budget check?"
    monkeypatch.setattr("workroom.model.generate", lambda *a: notes)
    monkeypatch.setattr("workroom.connectors.connect", lambda *a: nullcontext((None, "Test account")))
    policy = dict(id="internal", title="Buyer record", summary=(
        "Required text: PO-651\nRequired text: RFQ-87\nForbidden text: internal only\n"
        "Require an approved supplier, a valid quote and an independent budget check. "
        "Purchase requests must stay in draft until the operator reviews them."))
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: [policy])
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
    assert form.locator("code").all_inner_texts() == ["PO-651", "RFQ-87", "internal only"]
    assert page.locator(".decisions code").all_inner_texts() == ["PO-651", "RFQ-87", "internal only"]
    assert form.locator("[name=target]").input_value() == ""
    assert form.locator("[name=title]").is_disabled()
    body = form.locator("[name=body]").input_value()
    assert not form.locator("[name=body]").is_editable()
    assert "includes the budget" in form.inner_text()
    assert body == (
        "Draft purchase request awaiting operator review.\n"
        "PO-651\nRFQ-87\n"
        "We recommend Aster Tools (V01) at ₹45,000.00 with delivery in 6 days.\n"
        "Budget ₹50,000.00 · ₹5,000.00 would remain.\n"
        "No order placed or funds reserved.\n\n"
        "Is this an approved supplier?\n"
        "Do we have a valid quote?\n"
        "Has an independent budget check been completed?"
    )
    # Exercise the actual preview preflight without creating any external action.
    form.locator("[name=target]").fill("C12345")
    form.locator("[type=submit]").click()
    assert page.locator(".receipt pre").text_content() == body
    assert page.locator(".receipt .state").text_content() == "preview"
    form.locator("[name=kind]").select_option("gmail_draft")
    assert form.locator("[name=title]").input_value() == "Draft purchase request for review"
    assert not form.locator("[name=title]").is_editable()
    assert form.locator("[name=target]").input_value() == ""


@pytest.mark.parametrize("approve", [False, True])
def test_sales_draft_requires_approval_before_export_or_delivery(page, monkeypatch, approve):
    unsafe = '<img src=x onerror="alert(1)">'
    monkeypatch.setattr("workroom.github.organization", lambda name: {
        "name": unsafe if name.lower() == "acme" else "Harbor", "handle": name,
        "description": "Test", "source": "https://github.com/" + name})
    monkeypatch.setattr("workroom.model.generate", lambda *args: "How does onboarding work?")
    page.click('[href="#sales"]')
    page.wait_for_selector("[name=accounts]")
    page.fill('[name=brief]', "We build team tools.")
    page.fill('[name=accounts]', "Acme, acme, Harbor")
    page.click('#compose [type=submit]')
    page.wait_for_selector("#decision form")
    assert page.locator('#result article').count() == 2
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
    drafts = page.locator("#result .copy").all_inner_texts()
    assert form.locator("[name=body]").input_value() == drafts[0]
    assert form.locator("[name=title]").input_value() == "A question about your team’s workflow"
    form.locator("[name=title]").fill("Private note for the first recipient")
    form.locator("[name=target]").fill("first@example.org")
    form.get_by_label("Load draft").select_option(index=1)
    assert form.locator("[name=body]").input_value() == drafts[1]
    assert form.locator("[name=target]").input_value() == ""
    assert form.locator("[name=title]").input_value() == "A question about your team’s workflow"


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


def test_knuten_check_and_missing_selection_on_revision(page, monkeypatch):
    page.set_viewport_size({"width": 320, "height": 700})
    memory = [{"id": "policy", "title": "Returns", "summary": "Required text: R-457\nDo not promise a refund."},
              {"id": "shipping", "title": "Shipping", "summary": "Check the delivery date."}]
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: memory)

    def checked(settings, rules, text, source, channel="general"):
        return [dict(source=source, rule=r, status="pass", evidence=text) for r in rules]

    monkeypatch.setattr("workroom.policy.review", checked)
    answers = iter(["Order received.", "Order R-457 received."])
    monkeypatch.setattr("workroom.teams.generate", lambda *a, **kw: next(answers))
    page.reload()
    page.click(".knowledge summary")
    page.check("[value=policy]")
    page.check("[value=shipping]")
    page.fill("[name=brief]", "Reply to the customer")
    page.click("#add")
    page.fill(".role", "Support")
    page.fill(".task", "Draft a reply")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    assert page.inner_text(".decisions code") == "R-457"
    assert "Do not promise a refund." in page.inner_text(".decisions")
    assert "Check the delivery date." in page.inner_text(".decisions")
    assert "Revised" in page.inner_text("#result .contribution summary")
    page.click(".policy:not([open]) summary")
    assert "Looks consistent" in page.inner_text(".policy")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    memory.pop(0)
    page.get_by_text("Edit handoff", exact=True).click()
    page.wait_for_selector(".knowledge [required]")
    assert page.is_checked("[value=shipping]")
    page.click("#plan")
    assert page.locator(".knowledge [required]:invalid").count() == 1
    page.click("#compose [type=submit]")
    assert "#general/edit/" in page.url
    page.check(".knowledge [required]")
    monkeypatch.setattr("workroom.teams.generate", lambda *a, **kw: "Confirm the delivery date.")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    assert "Shipping" in page.inner_text(".decisions")
    assert "Returns" not in page.inner_text(".decisions")
    page.click('#decision [value="yes"]')
    page.wait_for_selector(".proposal")
    assert page.input_value(".proposal [name=title]") == "Project update"
    assert page.input_value(".proposal [name=body]") == "Confirm the delivery date."
    assert "Local policy checks" in page.inner_text(".policy summary")
    revised = page.url.split("/")[-1]
    page.click(".back")
    previous = page.get_by_label("Pass in a previously approved deliverable")
    pending = []
    page.route("**/deliverable", lambda route: pending.append(route))
    with page.expect_request("**/deliverable"):
        previous.select_option(index=1)
    page.wait_for_selector("#compose form.builder[inert]")
    pending[0].fulfill(status=409, json={"detail": "Knuten decisions changed."})
    page.get_by_text("Knuten decisions changed.", exact=True).wait_for()
    assert page.input_value("[name=context]") == ""
    page.unroute("**/deliverable")
    previous.select_option(index=1)
    pw.expect(page.locator("[name=context]")).to_have_value(
        "Approved run " + revised + "\nConfirm the delivery date.")


def test_failed_reload_guards_prior_selections_and_blocked_result(page, monkeypatch):
    memory = [{"id": "policy", "title": "Warranty", "summary": "Use case reference K-218 in the reply."}]
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: memory)
    monkeypatch.setattr("workroom.knuten.remember", lambda *a: "new")
    page.reload()
    page.click(".knowledge summary")
    page.check("[value=policy]")
    page.fill("[name=brief]", "Handle a warranty case")
    page.click("#add")
    page.fill(".role", "Support")
    page.fill(".task", "Draft a reply")
    page.get_by_text("Save a channel decision").click()
    page.fill("[name=title]", "Follow up")
    page.fill("[name=summary]", "Ask whether the issue is resolved.")
    page.route("**/api/work/memory/general", lambda route: route.fulfill(
        status=503, json={"detail": "Knuten unavailable"}) if route.request.method == "GET" else route.continue_())
    page.get_by_text("Save to Knuten").click()
    retry = page.get_by_text("Retry loading the handoff")
    retry.wait_for()
    assert page.locator("#compose form[inert]").count() == 1
    assert "Knuten unavailable" in page.inner_text("#compose")
    page.unroute("**/api/work/memory/general")
    retry.click()
    page.wait_for_selector("#compose form:not([inert])")
    assert page.is_checked("[value=policy]")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#result .blocked")
    assert "K-218" in page.inner_text("#result .blocked")
    assert page.inner_text(".decisions code") == "K-218"
    assert not page.locator("#decision form").count()


def test_policy_evidence_links_and_older_runs(page):
    page.set_viewport_size({"width": 320, "height": 740})
    key = uuid4().hex
    rule = "Avoid firm delivery promises."
    excerpt = "Guaranteed <img src=x> by tomorrow."
    job = dict(
        id=key, channel="general", brief="Answer the customer", created="2027-01-01", status="blocked",
        inputs={}, steps=[dict(actor="Knuten", created="2027-01-01", message="Loaded",
                              detail=[dict(title="Delivery", summary=rule)])],
        outcome=dict(agents=[dict(role="Support", task="Draft a reply", agent=1, answer=excerpt)],
                     missing=["Check the delivery promise."], forbidden_text=["<img src=x>" + "x" * 120],
                     policy_checks=[dict(source="Support", rule=rule, status="fail", evidence=excerpt),
                                    dict(source="Support", rule="Check the carrier.", status="uncertain", evidence=""),
                                    dict(source="Support", rule="Forbidden text: TOMORROW", status="fail",
                                         evidence="TOMORROW")]))
    page.route("**/api/work/jobs/" + key, lambda route: route.fulfill(json=job))
    page.goto(page.url.split("#")[0] + "#run/" + key)
    checks = page.locator(".policy[open]")
    assert "Possible conflict · Support" in checks.inner_text()
    assert "Uncertain" in checks.inner_text()
    assert checks.inner_text().count("No excerpt available.") == 2
    assert not page.locator("#result img").count()
    assert not checks.get_by_text("Reassign this task").count()
    checks.get_by_role("button", name=rule).click()
    assert page.inner_text(".decisions mark") == rule
    checks.get_by_role("button", name=excerpt).click()
    assert page.inner_text(".contribution[open] mark") == excerpt
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    job["outcome"].pop("policy_checks")
    page.reload()
    page.wait_for_selector(".decisions")
    assert not page.locator(".policy").count()


def test_monitor_focus_survives_refresh_and_falls_back_to_search(page):
    runs = [dict(id=uuid4().hex, brief="Review shipment", channel="general", status="running",
                 created="2026-12-31T00:00:00Z")]
    page.route("**/api/work/jobs", lambda route: route.fulfill(json=runs))
    page.clock.install()
    page.click("#monitor")
    page.focus("#overview .run")
    runs[0]["status"] = "review"
    page.clock.fast_forward(4100)
    page.wait_for_selector("#overview .review")
    assert page.locator("#overview .run:focus").count() == 1
    runs.clear()
    page.clock.fast_forward(4100)
    page.wait_for_selector("#overview .run", state="detached")
    assert page.locator("#search:focus").count() == 1


def test_connections_escape_when_click_does_not_focus_button(page):
    page.route("**/api/work/actions/services", lambda route: route.fulfill(json={}))
    page.evaluate("document.querySelector('#status').click()")
    page.wait_for_selector("#connections")
    page.keyboard.press("Escape")
    assert page.locator("#connections").is_hidden()
    assert page.locator("#status:focus").count() == 1


@pytest.fixture
def shared_note(tmp_path):
    from workroom.journal import Journal
    from workroom.memory_mcp import call
    journal = Journal(tmp_path)
    note = dict(title="Case <em>check</em>", summary="Required text: QA-88")
    call(journal, "general", "checkpoint", note)
    call(journal, "general", "propose", note)
    return note


def test_checkpoint_context_and_review(shared_note, page, monkeypatch):
    note = shared_note
    saved = []
    monkeypatch.setattr("workroom.knuten.remember", lambda *a: saved.append(a[2:]) or "saved")
    page.set_viewport_size({"width": 390, "height": 844})
    page.fill("[name=context]", "Existing evidence")
    page.get_by_text("Agent handoffs", exact=True).click()
    page.get_by_text("Add to context", exact=True).click()
    assert page.input_value("[name=context]").startswith("Existing evidence\n")
    assert "Case <em>check</em>" in page.input_value("[name=context]")
    assert not saved
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_text("Approve for Knuten", exact=True).click()
    page.get_by_text("Reject", exact=True).wait_for(state="detached")
    assert saved == [(note["title"], note["summary"])]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_memory_center(shared_note, page, monkeypatch):
    monkeypatch.setattr("workroom.knuten.memories", lambda *a: [dict(id="decision", **shared_note)])
    page.click("#memory-link")
    page.get_by_text("Knuten ID · decision").wait_for()
    assert page.locator("#note-feed").get_by_text("Case <em>check</em>").count() == 2
    page.once("dialog", lambda d: d.accept())
    page.click("#toggle-auto")
    page.get_by_text("Pause automatic handoffs").wait_for()
    page.select_option("#memory-channel", "engineering")
    page.get_by_text("No working notes yet.").wait_for()
    page.get_by_text("Enable automatic handoffs").wait_for()
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_source_only_survives_edit_and_mobile_layout(page):
    page.set_viewport_size({"width":390,"height":844})
    page.fill("[name=brief]", "Confirm current status")
    page.fill("[name=context]", "Awaiting dispatch.")
    page.check("[name=source_only]")
    page.click("#add")
    page.fill(".role", "Support")
    page.fill(".task", "Report the status")
    page.click("#compose [type=submit]")
    page.wait_for_selector("#decision form")
    page.get_by_text("Edit handoff", exact=True).click()
    page.wait_for_selector(".person")
    assert page.is_checked("[name=source_only]")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
