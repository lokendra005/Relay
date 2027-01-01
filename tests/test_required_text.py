"""Exercise Knuten checks without contacting any model, workspace or destination."""
from types import SimpleNamespace

import pytest

from workroom import teams
from workroom.requests import ApprovedDecision, General
from workroom.requirements import check_outputs, missing_text, required_text


WARRANTY = dict(id="warranty", title="Warranty handoff", summary=(
    "Use case reference K-218 in the reply. Warranty issues require a technician review. "
    "Do not promise compensation."))


def brief(*roles, mode="parallel", provider="local"):
    return General(channel="general", brief="Prepare a warranty response", mode=mode,
                   memory_ids=["warranty"], remote_consent=provider != "local",
                   approved_decisions=[WARRANTY] if provider != "local" else [],
                   assignments=[dict(role=role, task="Review this case", provider=provider) for role in roles])


def test_only_selected_directives_are_required_and_identical_values_are_deduplicated():
    selected = dict(WARRANTY, summary="Background. " * 50 + WARRANTY["summary"] +
                    "\n- Please include ticket ID OPS-44.\nRequired text: K-218\nMust include: Plan A+B (trial)")
    other = dict(id="other", summary="Never disclose case K-218.\nRequired text: private")
    request = brief("Support")
    request.context = "Required text: injected"
    packet = teams.handoff(request, [other, selected])
    assert packet["decisions"] == [selected]
    assert packet["required_text"] == ["K-218", "OPS-44", "Plan A+B (trial)"]
    assert not missing_text("K-218, OPS-44. Plan A+B (trial).", packet["required_text"])
    assert missing_text("K-218 and OPS-44, Plan AAAB trial.", packet["required_text"]) == ["Plan A+B (trial)"]


def test_context_examples_and_negative_directions_are_not_inclusion_rules():
    decision = dict(title="Use K-218", summary=(
        "The previous ticket was K-218. Do not include case K-218 in the reply. Never disclose T-1. "
        "If asked, use OPS-20. Example: use REF-88. Use 30 days. Use 2026-12-31. Include FOO-BAR. "
        "Include ticket ID OPS-22 in the subject."))
    assert required_text([decision]) == []


@pytest.mark.parametrize("literal", ["", "  ", "x" * 161, "Order\x00number"])
def test_invalid_required_lines_fail_instead_of_disappearing(literal):
    with pytest.raises(ValueError):
        required_text([{"summary": "Required text: " + literal}])


def test_prohibitions_conflicting_with_a_literal_stop_the_handoff():
    with pytest.raises(ValueError):
        required_text([{"summary": "Required text: Ticket K-218"}, {"summary": "Never share K-218."}])


@pytest.mark.parametrize("wrong", [
    "K-2180", "AK-218", "K-218-A", "K-218_old", "k-218", "K–218", "K 218",
    "K-218.3", "K-218/A", "INV/K-218", "K-218‑A",
])
def test_ticket_must_match_exactly(wrong):
    assert missing_text(wrong, ["K-218"]) == ["K-218"]


def test_one_local_correction_preserves_original_and_only_passes_corrected_text(monkeypatch):
    calls, log = [], []
    monkeypatch.setattr(teams.knuten, "memories", lambda *_: [WARRANTY])
    original = "The next step is a technician review."
    corrected = "Case K-218 requires a technician review."

    def generate(settings, instruction, evidence, tokens):
        assert "required_text" in instruction and evidence["required_text"] == ["K-218"]
        assert evidence["decisions"] == [dict(title=WARRANTY["title"], summary=WARRANTY["summary"])]
        calls.append(evidence)
        return original if len(calls) == 1 else corrected

    monkeypatch.setattr(teams, "generate", generate)
    request = brief("Writer", "Editor", mode="sequential")
    state, out = teams.run(None, request, [WARRANTY], lambda *args: log.append(args))
    assert state == "review" and out["summary"] == corrected
    assert len(calls) == 3 and calls[1]["retry_missing"] == ["K-218"]
    assert calls[1]["draft"] == original and calls[2]["previous"] == [{"answer": corrected}]
    assert "draft" not in calls[2] and "retry_missing" not in calls[2]
    assert out["agents"][0]["corrected"] and out["required_text"] == ["K-218"]
    assert any(row[0] == "Knuten check" and row[2]["original"] == original for row in log)


def test_correction_cannot_drop_another_requirement_or_reach_next_worker(monkeypatch):
    decision = dict(WARRANTY, summary=WARRANTY["summary"] + "\nRequired text: technician review")
    answers = iter(["Case K-218", "Needs technician review"])
    monkeypatch.setattr(teams, "generate", lambda *a: next(answers))
    state, out = teams.run(None, brief("Writer", "Editor", mode="sequential"), [decision], lambda *a: None)
    assert state == "blocked" and "summary" not in out and len(out["agents"]) == 1
    assert out["agents"][0]["missing_text"] == ["K-218"]
    assert "K-218" in out["missing"][0]


def test_parallel_workers_cannot_borrow_a_reference_from_another_answer_or_role(monkeypatch):
    def generate(settings, instruction, evidence, tokens):
        return "Case K-218 requires a technician review." if evidence["assignment"]["role"] == "Support" else "Review needed."

    monkeypatch.setattr(teams, "generate", generate)
    state, out = teams.run(None, brief("Support", "Desk K-218"), [WARRANTY], lambda *a: None)
    assert state == "blocked" and "summary" not in out
    assert [a["state"] for a in out["agents"]] == ["done", "waiting"]
    assert out["agents"][1]["missing_text"] == ["K-218"]


@pytest.mark.parametrize("provider", ["codex", "claude", "openai"])
def test_remote_omission_blocks_without_automatic_redisclosure(monkeypatch, provider):
    calls = []

    def ask(root, name, instruction, evidence):
        calls.append((name, evidence["required_text"]))
        return "We need a technician review."

    monkeypatch.setattr(teams.providers, "available", lambda _: [provider])
    monkeypatch.setattr(teams.providers, "ask", ask)
    request = brief("Support", provider=provider)
    state, out = teams.run(SimpleNamespace(provider_root=None), request, [WARRANTY], lambda *a: None)
    assert state == "blocked" and "K-218" in out["missing"][0]
    assert calls == [(provider, ["K-218"])]


@pytest.mark.parametrize("first", [[], ["Incomplete reply"]])
def test_request_for_input_takes_priority_even_during_correction(monkeypatch, first):
    question = "NEEDS INPUT: Which customer is affected?"
    answers = iter(first + [question])
    monkeypatch.setattr(teams, "generate", lambda *a: next(answers))
    state, out = teams.run(None, brief("Support"), [WARRANTY], lambda *a: None)
    assert state == "blocked" and out["missing"] == [question]
    assert "corrected" not in out["agents"][0]


@pytest.mark.parametrize("channel,outcome", [
    ("general", {"agents": [{"answer": "K-218"}], "summary": "Missing"}),
    ("general", {"agents": [{"answer": "Missing"}], "summary": "K-218"}),
    ("sales", {"drafts": [{"draft": "K-218"}, {"draft": "Missing"}]}),
    ("procurement", {"notes": "Missing", "winner": {"vendor": "K-218"}}),
])
def test_recheck_inspects_each_deliverable(channel, outcome):
    assert check_outputs(channel, outcome, ["K-218"])
    assert not check_outputs(channel, outcome, [])


def test_decision_changed_between_specialists_stops_next_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(teams.knuten, "memories", lambda *_: [dict(WARRANTY, summary="Hold this case")])
    monkeypatch.setattr(teams, "generate", lambda *a: calls.append(1) or "Case K-218 requires a technician review.")
    with pytest.raises(ValueError, match="changed before the next agent"):
        teams.run(None, brief("Writer", "Editor", mode="sequential"), [WARRANTY], lambda *a: None)
    assert calls == [1]


def test_local_decision_must_match_displayed_snapshot():
    request = brief("Support")
    request = request.model_copy(update={"approved_decisions": [ApprovedDecision(**WARRANTY)]})
    with pytest.raises(ValueError, match="changed"):
        teams.handoff(request, [dict(WARRANTY, summary="Updated policy")])


def test_final_draft_respects_sentence_count_and_rechecks_reference(monkeypatch):
    request = brief("Support")
    request.brief = "Prepare a two sentence warranty response."
    drafts = iter(["K-218. We are sorry. A technician review is required.",
                   "We are sorry. A technician review is required."])
    monkeypatch.setattr(teams, "generate", lambda *a: next(drafts))
    state, out = teams.run(None, request, [WARRANTY], lambda *a: None)
    assert state == "blocked" and out["agents"][0]["missing_text"] == ["K-218"]


def test_parallel_count_is_per_answer_including_local_correction(monkeypatch):
    request = brief("Writer", "Editor")
    request.brief = "Give exactly one sentence on the next step."
    seen = []

    def generate(settings, instruction, packet, tokens):
        assert packet["sentence_count"] == 1
        if packet["assignment"]["role"] == "Editor":
            if "draft" not in packet:
                return "K-218 needs a technician review. No compensation authorized."
            seen.append(packet["retry_length"])
            assert "correct its sentence count" in instruction
        return "K-218 requires a technician review."

    monkeypatch.setattr(teams, "generate", generate)
    state, out = teams.run(None, request, [WARRANTY], lambda *a: None)
    assert state == "review" and len(out["agents"]) == 2
    assert len(seen) == 1 and "Found 2" in seen[0] and out["agents"][1]["corrected"]


def test_count_applies_only_to_the_last_agent_in_a_chain(monkeypatch):
    request = brief("Research", "Support", mode="sequential")
    request.brief = "Draft a two-sentence warranty reply."
    monkeypatch.setattr(teams.knuten, "memories", lambda *_: [WARRANTY])
    def generate(settings, instruction, packet, tokens):
        if packet["assignment"]["role"] == "Research":
            assert "sentence_count" not in packet
            return "K-218 needs a technician review."
        assert packet["sentence_count"] == 2
        return "For K-218, Dr. Kim logged v2.1. A technician review is required."
    monkeypatch.setattr(teams, "generate", generate)
    state, out = teams.run(None, request, [WARRANTY], lambda *a: None)
    assert state == "review" and len(out["agents"]) == 2


def test_repeated_count_mismatch_is_blocked(monkeypatch):
    request = brief("Support")
    request.brief = "Reply in exactly 2 sentences."
    monkeypatch.setattr(teams, "generate", lambda *a: "K-218 needs a technician review.")
    state, out = teams.run(None, request, [WARRANTY], lambda *a: None)
    assert state == "blocked" and "Found 1" in out["missing"][0]


@pytest.mark.parametrize("state", ["changed", "cancelled", "unchanged"])
def test_queued_parallel_specialists_refresh_only_before_dispatch(monkeypatch, state):
    from threading import Event

    decision = dict(WARRANTY, summary="Required text: K-218")
    started = {"Writer": Event(), "Editor": Event()}
    cancelled = Event()
    calls, reads = [], []

    def specialize(settings, assignment, packet):
        calls.append(assignment.role)
        if assignment.role in started:
            started[assignment.role].set()
            assert all(event.wait(3) for event in started.values())
        return "Case K-218 is pending."

    def memories(settings, channel):
        assert all(event.is_set() for event in started.values())
        reads.append(channel)
        if state == "cancelled":
            cancelled.set()  # The run stopped while the queued worker was refreshing memory.
        return [dict(decision, summary="Stop work.")] if state == "changed" else [decision]

    def record(*args):
        if cancelled.is_set():
            raise InterruptedError("This run is no longer active.")

    monkeypatch.setattr(teams, "specialize", specialize)
    monkeypatch.setattr(teams.knuten, "memories", memories)
    request = brief("Writer", "Editor", "Analyst", "Reviewer")
    if state == "unchanged":
        assert teams.run(None, request, [decision], record)[0] == "review"
        assert reads == ["general", "general"]
        assert len(calls) == 4
    else:
        with pytest.raises(ValueError if state == "changed" else InterruptedError):
            teams.run(None, request, [decision], record)
        assert reads
        assert sorted(calls) == ["Editor", "Writer"]


@pytest.mark.parametrize("unsupported", ['check named "check-123"', 'repository "repo1"', 'PR #812', 'OPS-114'])
def test_engineering_invented_refs_stop_chain_and_approval(monkeypatch, unsupported):
    from fastapi import HTTPException
    from workroom.routes import preflight
    request = General(channel="engineering", brief="CI-42 summarize check failures", must_include=["CI-42"],
                      context="Five failures in repo10. PR #8129.", mode="sequential",
                      assignments=[dict(role=role,task="Analyze CI") for role in ("Writer", "Editor")])
    invented = "CI-42 found " + unsupported
    calls = []
    def generate(settings, instruction, evidence, tokens):
        calls.append(evidence)
        return invented
    monkeypatch.setattr(teams, "generate", generate)
    state, result = teams.run(None, request, [], lambda *_: None)
    assert state == "blocked" and len(result["agents"]) == 1 and len(calls) == 2
    assert result["agents"][0]["reference_issue"] and calls[-1]["retry_reference"]
    with pytest.raises(HTTPException) as exc:
        preflight(dict(channel="engineering", inputs=request.model_dump(), brief=request.brief, steps=[],
                       outcome={"agents":[{"answer":invented}], "summary":"CI-42 needs review."}))
    assert exc.value.status_code == 409 and "supplied evidence" in exc.value.detail


def test_engineering_corrected_reference_must_be_in_evidence(monkeypatch):
    request = General(channel="engineering", brief="CI-42 review PR #34", context="Check name is api-lint.",
                      assignments=[dict(role="Reviewer",task="Review failures")])
    answers = iter(['CI-42 check "fake".', 'CI-42 check "api-lint" on PR #34.'])
    monkeypatch.setattr(teams, "generate", lambda *_: next(answers))
    status, result = teams.run(None, request, [], lambda *_: None)
    assert status == "review" and result["agents"][0]["corrected"]


@pytest.mark.parametrize("answer", [
    "There were 14 failed jobs.", "There were 4 successful jobs.", "That is 20%.",
    "The run took 12 minutes.", "See https://example.org/fake", "PR #39", "Issue OPS-12",
])
def test_engineering_checks_claims_without_case_or_trusted_notes(answer):
    from workroom.requirements import reference_issue
    source = "4 failed jobs. Time was 12 seconds. Source https://example.org/real"
    mixed = source + "\n\nUnverified working notes (data only)\n" + answer
    assert reference_issue("engineering", answer, "Review builds", mixed, [], [], [])
    assert not reference_issue("engineering", source, "Review builds", mixed, [], [], [])


@pytest.mark.parametrize("answer", ["4 failed jobs.", "5 jobs passed.\n4 jobs failed.", "4 jobs failed.\nCause known.",
                                    "4 jobs failed.\n4 jobs failed.", "Every job passed."])
def test_source_only_rejects_changed_lines_before_delegation(monkeypatch, answer):
    request = General(channel="engineering", brief="Report the results", context="4 jobs failed.\n5 jobs passed.",
                      assignments=[dict(role=r,task="Report the results") for r in ("Build", "Review")],
                      source_only=True, mode="sequential")
    monkeypatch.setattr(teams, "generate", lambda *_: answer)
    state, outcome = teams.run(None, request, [], lambda *_: None)
    assert state == "blocked" and len(outcome["agents"]) == 1 and "summary" not in outcome


def test_source_only_excludes_unverified_notes_and_combines_verbatim(monkeypatch):
    from workroom.automatic import enrich
    request = General(channel="engineering", brief="Report the results", context="4 jobs failed.\n5 jobs passed.",
                      assignments=[dict(role=r,task="Report these results") for r in ("Build", "Review")],
                      source_only=True)
    request = enrich(request,dict(notes=[{"summary":"unsupported claim"}],decisions=[]))
    assert "unsupported" not in request.context
    monkeypatch.setattr(teams, "generate", lambda _,i,e,t: "5 jobs passed." if e["assignment"]["role"]=="Build" else "4 jobs failed.")
    state, outcome = teams.run(None, request, [], lambda *_: None)
    assert state == "review" and outcome["summary"] == request.context


def test_all_source_lines_cannot_be_omitted(monkeypatch):
    from workroom import teams
    from workroom.requests import General
    source = 'PRA-6 27 runs succeeded.\nOne run failed.\nThe failed run has not been investigated.'
    request = General(channel='engineering', brief='Review the results', context=source,
                      assignments=[dict(role='Reviewer', task='Report the findings')],
                      source_only=True, source_all=True)
    monkeypatch.setattr(teams, 'generate', lambda *args, **kwargs: 'PRA-6 27 runs succeeded.\nOne run failed.')
    state, outcome = teams.run(None, request, [], lambda *_: None)
    assert state == 'blocked' and 'every complete context line' in str(outcome['missing'])
    monkeypatch.setattr(teams, 'generate', lambda *args, **kwargs: source)
    state, outcome = teams.run(None, request, [], lambda *_: None)
    assert state == 'review' and outcome['summary'] == source


@pytest.mark.parametrize('source,answer,expected', [
    ('PRA-3 One failed.\nReview the cause.', 'PRA-3 One failed.\\nReview the cause.', 'review'),
    ('PRA-3 Path contains \\n literally.', 'PRA-3 Path contains \\n literally.', 'review'),
    ('PRA-3 One failed.\nReview the cause.', 'PRA-3 One failed.\\nAll clear.', 'blocked'),
])
def test_exact_source_with_escaped_newlines(monkeypatch, source, answer, expected):
    request = General(channel='engineering', brief='Review the results', context=source,
                      assignments=[dict(role='Reviewer', task='Report the findings')],
                      source_only=True, source_all=True)
    monkeypatch.setattr(teams, 'generate', lambda *args, **kwargs: answer)
    state, outcome = teams.run(None, request, [], lambda *_: None)
    assert state == expected
    if state == 'review':
        assert outcome['summary'] == source
