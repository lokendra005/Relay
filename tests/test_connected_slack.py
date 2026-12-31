"""Exercise the signed-in Slack adapter without a Slack connection."""
from unittest.mock import Mock, call

import pytest

from workroom import connected_slack
from workroom.sources import Source


ITEM = Source(service="slack", target="C12345", id="1730011055.012345")
ACTION = dict(kind="slack", target=ITEM.target, account="T123 · U123",
              body="Order #42, R&D\n• Margin > 3%\n- Budget < $2,000.00")
LINK = "https://team.slack.com/archives/C12345/p1730011055012345"
SENT = {"channel": ITEM.target, "ts": ITEM.id, "ok": True}
READ = call("slack.slack_read_thread", channel_id=ITEM.target, message_ts=ITEM.id,
            limit=1, include_structured_content=True)


def thread(**changes):
    message = dict(user="U123", ts=ITEM.id, text=ACTION["body"], thread_ts="", message_reference="ref", bot_id=None)
    return {"slack_data": {"schema_version": 1, "ok": True, "channel_id": ITEM.target, "message_ts": ITEM.id,
                           "messages": [message | changes]}}


def test_exact_parent_text_only():
    client = Mock()
    client.call.return_value = thread(text="A\n<@U234>", thread_ts=ITEM.id, files=[{"url": "ignore"}])
    assert connected_slack.source(client, ITEM) == (
        "Slack · C12345 · 1730011055.012345", "Slack message", "A\n<@U234>")
    assert client.call.call_args_list == [READ]


@pytest.mark.parametrize("overrides", [
    {"schema_version": 2}, {"ok": False}, {"channel_id": "C99999"}, {"message_ts": "1.2"}, {"messages": []},
])
def test_unverified_thread(overrides):
    client = Mock()
    data = thread()
    data["slack_data"].update(overrides)
    client.call.return_value = data
    with pytest.raises(ValueError):
        connected_slack.source(client, ITEM)
    assert client.call.call_args_list == [READ]


@pytest.mark.parametrize("response", [
    {"result": "Formatted transcript"}, thread(text=" \n"), thread(text=None), thread(ts="1.2"),
    thread(thread_ts="1.2"), thread(channel="C99999"), thread(channel_id="C99999"),
])
def test_no_transcript_or_nearby_message_fallback(response):
    client = Mock()
    client.call.return_value = response
    with pytest.raises(ValueError):
        connected_slack.source(client, ITEM)


@pytest.mark.parametrize("result", [
    SENT, {"slack_data": {"channel_id": ITEM.target, "message_ts": ITEM.id}}, {"permalink": LINK},
    {"result": f"Sent [message]({LINK})."}, {"result": LINK.replace("team.", "")},
])
def test_exact_post_and_verified_receipt(result):
    client = Mock()
    client.call.side_effect = [result, thread()]
    assert connected_slack.deliver(client, ACTION) == {"id": ITEM.id, "url": "", "verified": True}
    assert client.call.call_args_list == [
        call("slack.slack_send_message", channel_id=ITEM.target, message=ACTION["body"], unfurl_app_links=False),
        READ,
    ]


@pytest.mark.parametrize("result", [
    {"ts": ITEM.id}, SENT | {"ok": False}, SENT | {"channel": "C99999"}, SENT | {"ts": "not-a-ts"},
    {"result": "sent " + ITEM.id}, {"result": LINK + " " + LINK}, {"result": LINK + "0"},
    {"result": LINK.replace("C12345", "C99999")}, {"result": LINK.replace("slack.com", "slack.com.example.org")},
    {"result": "https://example.org/?link=" + LINK}, {"result": LINK + "/extra"},
])
def test_untrusted_response_never_retried_or_read(result):
    client = Mock()
    client.call.return_value = result
    with pytest.raises(ValueError):
        connected_slack.deliver(client, ACTION)
    assert client.call.call_count == 1


@pytest.mark.parametrize("change", [{"user": "U999"}, {"user": None, "bot_id": "U123"},
                                    {"text": ACTION["body"] + " "}, {"ts": "1.2"}])
def test_wrong_author_or_content_never_verified_or_retried(change):
    client = Mock()
    client.call.side_effect = [SENT, thread(**change)]
    with pytest.raises(ValueError):
        connected_slack.deliver(client, ACTION)
    assert client.call.call_count == 2


@pytest.mark.parametrize("body", [
    "@here", "cc <@U123>", "<!channel>", "<!subteam^S123>", "<#C12345>",
    "&lt;!everyone&gt;", "&#64;channel", "[order](slack://open)", "[order][1]", "https://example.org",
])
def test_never_send_mentions_or_active_markup(body):
    client = Mock()
    with pytest.raises(ValueError):
        connected_slack.deliver(client, ACTION | {"body": body})
    client.call.assert_not_called()


APP_ACK = {"message_link": LINK, "message_context": {"message_ts": ITEM.id, "channel_id": ITEM.target}}
ATTRIBUTION = " *Sent using* <@UBOT123>"
BOT = {"result": "User ID: UBOT123\nUsername: chatgpt\nReal Name: ChatGPT\nBot: Yes"}


def test_message_context_and_app_attribution_are_verified_and_disclosed():
    client = Mock()
    post = thread(text=ACTION["body"] + ATTRIBUTION, app_id="A097V82EGG2")
    client.call.side_effect = [APP_ACK, post, BOT]
    saved = []
    result = connected_slack.deliver(client, ACTION, saved.append)
    assert saved == [dict(id=ITEM.id, url=LINK)]
    assert result == dict(id=ITEM.id, url=LINK, verified=True, attribution="Sent using ChatGPT")
    assert client.call.call_args_list[1:] == [READ, call("slack.slack_read_user_profile", user_id="UBOT123")]


@pytest.mark.parametrize("changes", [
    {"message_link": LINK.replace("C12345", "C99999")}, {"message_link": LINK + "?redirect=test"},
    {"message_link": LINK[:-1] + "8"}, {"message_context": None}, {"error": "failed"},
    {"message_context": {"message_ts": "9.1", "channel_id": ITEM.target}},
    {"message_context": {"message_ts": ITEM.id, "channel_id": "C99999"}},
    {"ts": ITEM.id, "channel": "C99999"},
])
def test_message_context_must_agree_with_provider_link(changes):
    with pytest.raises(ValueError):
        connected_slack.reference(APP_ACK | changes, ITEM.target)


@pytest.mark.parametrize("values,profile", [
    (dict(app_id="OTHER"), BOT), (dict(edited={"ts": "9.9"}), BOT), (dict(files=[{}]), BOT),
    (dict(text=ACTION["body"] + "extra" + ATTRIBUTION), BOT),
    (dict(text=ACTION["body"] + ATTRIBUTION + "extra"), BOT),
    ({}, {"result": BOT["result"].replace("UBOT123", "UOTHER")}),
    ({}, {"result": BOT["result"].replace("Yes", "No")}),
    ({}, {"result": BOT["result"].replace("chatgpt", "another")}),
])
def test_slack_rejects_false_attribution_modified_content_or_bot(values, profile):
    client = Mock()
    client.call.side_effect = [APP_ACK, thread(**(dict(text=ACTION["body"] + ATTRIBUTION, app_id="A097V82EGG2") | values)), profile]
    with pytest.raises(ValueError):
        connected_slack.deliver(client, ACTION)
