"""Phase 9.5 Step 2 — Meta's WhatsApp wire format (app/channels/whatsapp_schema.py).

Parsing runs against `tests/fixtures/whatsapp/`, built from Meta's documented
example payloads; Step 3 adds live captures beside them. Builders are tested
at every documented limit boundary, because a payload Meta refuses is a
customer-visible failure.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.channels.whatsapp_schema import (
    BUTTON_TITLE_MAX,
    INTERACTIVE_BODY_MAX,
    LIST_ROW_TITLE_MAX,
    TEXT_BODY_MAX,
    AccountEvent,
    CarouselCard,
    InboundMessage,
    ListRow,
    OtherChange,
    StatusUpdate,
    WhatsAppPayloadError,
    carousel_message,
    classify_error,
    cta_url_message,
    graph_url,
    list_message,
    parse_graph_error,
    parse_webhook,
    read_receipt,
    redacted,
    reply_buttons_message,
    text_message,
    truncate,
)

FIXTURES = Path(__file__).parent / "fixtures" / "whatsapp"
USER = "16505551234"
PNID = "106540352242922"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _only_message(name: str) -> InboundMessage:
    events = parse_webhook(_load(name))
    assert len(events) == 1, events
    assert isinstance(events[0], InboundMessage)
    return events[0]


# --- parsing -----------------------------------------------------------------


def test_a_text_message_carries_routing_sender_and_body():
    m = _only_message("text")
    assert (m.phone_number_id, m.wa_id, m.kind) == (PNID, USER, "text")
    assert m.message_id == "wamid.TEXT_1"
    assert m.timestamp == 1749416383
    assert m.profile_name == "Pablo Morales"
    assert m.as_turn_text() == "Does it come in another color?"


@pytest.mark.parametrize(
    ("fixture", "reply_id", "text"),
    [
        ("button_reply", "change-button", "Change"),
        ("list_reply", "priority_express", "Priority Mail Express"),
        ("template_button", "Unsubscribe", "Unsubscribe"),
    ],
)
def test_every_tap_shape_becomes_a_reply_with_its_id(fixture, reply_id, text):
    m = _only_message(fixture)
    assert m.kind == "reply"
    assert m.reply_id == reply_id
    assert m.as_turn_text() == text


def test_a_tap_keeps_the_message_it_answered():
    assert _only_message("button_reply").context_id == "wamid.EARLIER_1"


def test_a_captioned_photo_reads_as_its_caption_plus_what_it_was():
    m = _only_message("image_caption")
    assert (m.kind, m.media_id, m.media_mime_type) == ("media", "1003383421387256", "image/jpeg")
    assert m.media_url.startswith("https://lookaside.fbsbx.com/")
    assert m.as_turn_text() == "Taj Mahal (sent a photo)"


def test_a_voice_note_is_flagged_and_left_for_the_adapter():
    """Transcription (Step 11) or a fixed "please type" reply is the
    adapter's decision — the parser must not invent text for audio."""
    m = _only_message("audio_voice")
    assert (m.type, m.kind, m.voice) == ("audio", "media", True)
    assert m.as_turn_text() is None


def test_a_location_reads_as_a_sentence_the_model_can_use():
    m = _only_message("location")
    assert m.location.name == "Philz Coffee"
    assert m.as_turn_text() == (
        "Shared a location: Philz Coffee, 101 Forest Ave, Palo Alto, CA 94301 "
        "(37.44221496582, -122.16165924072)"
    )


@pytest.mark.parametrize("fixture", ["reaction", "sticker", "unsupported"])
def test_reactions_stickers_and_unsupported_types_ask_for_no_reply(fixture):
    """A 👍 answered by the bot is a billable message nobody wanted."""
    assert _only_message(fixture).as_turn_text() is None


def test_a_reaction_records_what_it_reacted_to():
    m = _only_message("reaction")
    assert (m.reacted_to, m.emoji) == ("wamid.EARLIER_1", "\N{THUMBS UP SIGN}")


def test_a_sent_status_carries_pricing():
    (status,) = parse_webhook(_load("status_sent"))
    assert isinstance(status, StatusUpdate)
    assert (status.status, status.recipient_id, status.billable) == ("sent", USER, False)
    assert status.pricing_type == "free_customer_service"


def test_a_failed_status_carries_metas_error_and_its_category():
    (status,) = parse_webhook(_load("status_failed"))
    assert status.status == "failed"
    (error,) = status.errors
    assert error.code == 131047
    assert error.category == "window_closed"
    assert "24 hours" in error.details


def test_a_partner_removed_event_names_the_reason():
    (event,) = parse_webhook(_load("account_update_partner_removed"))
    assert isinstance(event, AccountEvent)
    assert (event.event, event.reason, event.initiated_by) == (
        "PARTNER_REMOVED",
        "PRIMARY_INACTIVITY",
        "SYSTEM",
    )
    assert event.messaging_account_id == "102290129340398"


def test_one_delivery_can_batch_entries_messages_and_statuses_in_order():
    events = parse_webhook(_load("batched"))
    kinds = [type(e).__name__ for e in events]
    assert kinds == ["InboundMessage", "InboundMessage", "StatusUpdate", "OtherChange"]
    assert [e.message_id for e in events[:2]] == ["wamid.BATCH_1", "wamid.BATCH_2"]
    assert isinstance(events[3], OtherChange) and events[3].field == "history"


@pytest.mark.parametrize(
    "payload",
    [None, [], "x", {}, {"object": "page", "entry": []}, {"object": "whatsapp_business_account"}],
)
def test_anything_that_isnt_a_whatsapp_webhook_yields_nothing(payload):
    assert parse_webhook(payload) == []


def test_a_malformed_message_is_skipped_without_losing_the_rest_of_the_batch():
    payload = _load("batched")
    messages = payload["entry"][0]["changes"][0]["value"]["messages"]
    messages.insert(0, {"type": "text"})  # no from, no id
    messages.insert(1, "garbage")
    events = parse_webhook(payload)
    ids = [e.message_id for e in events if isinstance(e, InboundMessage)]
    assert ids == ["wamid.BATCH_1", "wamid.BATCH_2"]


def test_a_messages_change_without_a_phone_number_id_is_skipped():
    """No routing key means no bot — never guess one."""
    payload = _load("text")
    del payload["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"]
    assert parse_webhook(payload) == []


def test_an_unknown_interactive_shape_is_unsupported_not_a_crash():
    payload = _load("button_reply")
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["interactive"] = {"type": "nfm_reply"}
    assert _only_message_from(payload).kind == "unsupported"


def _only_message_from(payload: dict) -> InboundMessage:
    (event,) = parse_webhook(payload)
    return event


def test_a_graph_error_body_parses_with_its_code():
    error = parse_graph_error(
        {
            "error": {
                "message": "Your access token has expired.",
                "type": "OAuthException",
                "code": 190,
            }
        }
    )
    assert (error.code, error.category) == (190, "auth")
    assert parse_graph_error({"messages": []}) is None


# --- builders ------------------------------------------------------------------


def test_text_message_shape():
    assert text_message(USER, "Hello") == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": USER,
        "type": "text",
        "text": {"body": "Hello", "preview_url": False},
    }


def test_text_body_limit_boundary():
    text_message(USER, "x" * TEXT_BODY_MAX)
    with pytest.raises(WhatsAppPayloadError, match="4096"):
        text_message(USER, "x" * (TEXT_BODY_MAX + 1))


def test_reply_buttons_match_metas_documented_shape():
    message = reply_buttons_message(
        USER, "Pick one", [("r:yes", "Yes"), ("r:no", "No")], footer="Harbor View"
    )
    assert message["type"] == "interactive"
    assert message["interactive"] == {
        "type": "button",
        "body": {"text": "Pick one"},
        "action": {
            "buttons": [
                {"type": "reply", "reply": {"id": "r:yes", "title": "Yes"}},
                {"type": "reply", "reply": {"id": "r:no", "title": "No"}},
            ]
        },
        "footer": {"text": "Harbor View"},
    }


def test_reply_buttons_enforce_every_documented_limit():
    three = [("a", "A"), ("b", "B"), ("c", "C")]
    reply_buttons_message(USER, "x" * INTERACTIVE_BODY_MAX, three)
    with pytest.raises(WhatsAppPayloadError, match="1024"):
        reply_buttons_message(USER, "x" * (INTERACTIVE_BODY_MAX + 1), three)
    with pytest.raises(WhatsAppPayloadError, match="1-3"):
        reply_buttons_message(USER, "body", [*three, ("d", "D")])
    with pytest.raises(WhatsAppPayloadError, match="20"):
        reply_buttons_message(USER, "body", [("a", "x" * (BUTTON_TITLE_MAX + 1))])
    with pytest.raises(WhatsAppPayloadError, match="titles must be unique"):
        reply_buttons_message(USER, "body", [("a", "Same"), ("b", "Same")])
    with pytest.raises(WhatsAppPayloadError, match="ids must be unique"):
        reply_buttons_message(USER, "body", [("a", "One"), ("a", "Two")])


def test_an_image_header_uses_a_link():
    message = reply_buttons_message(
        USER, "body", [("a", "A")], header_image_url="https://example.com/room.jpg"
    )
    assert message["interactive"]["header"] == {
        "type": "image",
        "image": {"link": "https://example.com/room.jpg"},
    }
    with pytest.raises(WhatsAppPayloadError, match="one header"):
        reply_buttons_message(
            USER, "body", [("a", "A")], header_text="Hi", header_image_url="https://x.io/a.jpg"
        )


def test_list_message_shape_and_limits():
    rows = [ListRow(id=f"r:{i}", title=f"Option {i}", description="Detail") for i in range(10)]
    message = list_message(USER, "Choose", "Options", rows, section_title="Rooms")
    action = message["interactive"]["action"]
    assert action["button"] == "Options"
    assert action["sections"][0]["title"] == "Rooms"
    assert action["sections"][0]["rows"][0] == {
        "id": "r:0",
        "title": "Option 0",
        "description": "Detail",
    }
    with pytest.raises(WhatsAppPayloadError, match="1-10"):
        list_message(USER, "Choose", "Options", [*rows, ListRow(id="r:10", title="Eleven")])
    with pytest.raises(WhatsAppPayloadError, match="24"):
        list_message(USER, "Choose", "Options", [ListRow(id="r", title="x" * 25)])
    assert LIST_ROW_TITLE_MAX == 24
    with pytest.raises(WhatsAppPayloadError, match="unique"):
        list_message(USER, "Choose", "Options", [ListRow("r", "A"), ListRow("r", "B")])


def test_cta_url_shape_and_url_check():
    message = cta_url_message(USER, "See the menu", "Open menu", "https://example.com/menu")
    assert message["interactive"]["action"] == {
        "name": "cta_url",
        "parameters": {"display_text": "Open menu", "url": "https://example.com/menu"},
    }
    with pytest.raises(WhatsAppPayloadError, match="http"):
        cta_url_message(USER, "body", "Open", "javascript:alert(1)")


def _card(n: int, **kw) -> CarouselCard:
    return CarouselCard(media_url=f"https://example.com/{n}.jpg", body=f"Room {n}", **kw)


def test_carousel_shape_with_quick_replies():
    cards = [_card(i, quick_replies=((f"r:book-{i}", "Book"),)) for i in range(2)]
    message = carousel_message(USER, "Two rooms free tonight:", cards)
    interactive = message["interactive"]
    assert interactive["type"] == "carousel"
    assert interactive["body"] == {"text": "Two rooms free tonight:"}
    first = interactive["action"]["cards"][0]
    assert first["card_index"] == 0
    assert first["header"] == {"type": "image", "image": {"link": "https://example.com/0.jpg"}}
    assert first["body"] == {"text": "Room 0"}
    assert first["action"] == {
        "buttons": [{"type": "quick_reply", "quick_reply": {"id": "r:book-0", "title": "Book"}}]
    }


def test_carousel_shape_with_url_buttons():
    cards = [_card(i, url_button=("View", f"https://example.com/r/{i}")) for i in range(3)]
    action = carousel_message(USER, "Rooms", cards)["interactive"]["action"]["cards"][2]["action"]
    assert action == {
        "name": "cta_url",
        "parameters": {"display_text": "View", "url": "https://example.com/r/2"},
    }


def test_carousel_card_count_and_uniformity_are_enforced():
    one = [_card(0, quick_replies=(("a", "A"),))]
    with pytest.raises(WhatsAppPayloadError, match="2-10"):
        carousel_message(USER, "Rooms", one)
    mixed = [_card(0, quick_replies=(("a", "A"),)), _card(1, url_button=("View", "https://x.io"))]
    with pytest.raises(WhatsAppPayloadError, match="same button type"):
        carousel_message(USER, "Rooms", mixed)
    uneven = [
        _card(0, quick_replies=(("a", "A"),)),
        _card(1, quick_replies=(("b", "B"), ("c", "C"))),
    ]
    with pytest.raises(WhatsAppPayloadError, match="same button type"):
        carousel_message(USER, "Rooms", uneven)


def test_carousel_card_body_limits():
    long_body = [
        CarouselCard(
            media_url="https://example.com/a.jpg", body="x" * 161, quick_replies=(("a", "A"),)
        ),
        _card(1, quick_replies=(("b", "B"),)),
    ]
    with pytest.raises(WhatsAppPayloadError, match="160"):
        carousel_message(USER, "Rooms", long_body)
    breaks = [
        CarouselCard(
            media_url="https://example.com/a.jpg", body="a\nb\nc\nd", quick_replies=(("a", "A"),)
        ),
        _card(1, quick_replies=(("b", "B"),)),
    ]
    with pytest.raises(WhatsAppPayloadError, match="line breaks"):
        carousel_message(USER, "Rooms", breaks)


def test_read_receipt_with_and_without_typing():
    assert read_receipt("wamid.X") == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.X",
        "typing_indicator": {"type": "text"},
    }
    assert "typing_indicator" not in read_receipt("wamid.X", typing=False)


@pytest.mark.parametrize("to", ["", "not-a-number", "+92 300 1234567"])
def test_a_recipient_must_be_a_phone_number(to):
    with pytest.raises(WhatsAppPayloadError):
        text_message(to, "hi")


def test_empty_text_is_refused_everywhere():
    with pytest.raises(WhatsAppPayloadError, match="empty"):
        text_message(USER, "   ")
    with pytest.raises(WhatsAppPayloadError, match="empty"):
        reply_buttons_message(USER, "", [("a", "A")])


def test_truncate_marks_a_cut_and_leaves_short_text_alone():
    assert truncate("short", 20) == "short"
    cut = truncate("Deluxe King Room with Sea View", 20)
    assert len(cut) <= 20 and cut.endswith("…")
    assert truncate("x" * 20, 20) == "x" * 20


# --- URLs, errors, redaction ---------------------------------------------------


def test_graph_url_is_absolute_and_versioned():
    assert graph_url("1241245049065370", "messages") == (
        "https://graph.facebook.com/v26.0/1241245049065370/messages"
    )
    assert graph_url("1241245049065370").endswith("/v26.0/1241245049065370")


@pytest.mark.parametrize("bad", ["", "../me", "123/messages", "me", "1 2"])
def test_graph_url_refuses_anything_but_digits(bad):
    with pytest.raises(WhatsAppPayloadError):
        graph_url(bad)


@pytest.mark.parametrize(
    ("code", "category"),
    [
        (131047, "window_closed"),
        (130429, "retry"),
        (131056, "retry"),
        (131000, "retry"),
        (190, "auth"),
        (131026, "recipient"),
        (368, "policy"),
        (100, "payload"),
        (133016, "registration"),
        (999999, "unknown"),
        (None, "unknown"),
    ],
)
def test_error_codes_classify(code, category):
    assert classify_error(code) == category


def test_redaction_removes_every_customer_detail_and_keeps_the_structure():
    for name in ("text", "location", "image_caption", "status_failed", "list_reply"):
        clean = json.dumps(redacted(_load(name)))
        for secret in (
            USER,
            "Pablo Morales",
            "Does it come in another color?",
            "Philz Coffee",
            "101 Forest Ave",
            "37.44221496582",
            "Taj Mahal",
            "lookaside.fbsbx.com",
            "Priority Mail Express",
        ):
            assert secret not in clean, (name, secret)
    kept = redacted(_load("status_failed"))
    status = kept["entry"][0]["changes"][0]["value"]["statuses"][0]
    assert status["status"] == "failed"
    assert status["errors"][0]["code"] == 131047
    assert kept["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] == PNID


# --- business-scoped user ids (BSUID, Meta 2026) -----------------------------------

BSUID = "US.13491208655302741918"


def test_a_2026_payload_keys_the_customer_by_bsuid_and_replies_to_the_phone():
    m = _only_message("text_with_bsuid")
    assert (m.wa_id, m.user_id) == (USER, BSUID)
    assert m.customer_key == BSUID, "the durable identity is the BSUID"
    assert m.reply_address == USER, "Meta: `to` (phone) takes precedence"
    assert m.profile_name == "Pablo Morales"


def test_a_username_adopter_with_no_phone_number_is_not_dropped():
    """Before the fix, a message without `from` was skipped — silently
    ignoring every customer who had adopted a WhatsApp username."""
    m = _only_message("text_username_adopter")
    assert m.wa_id is None
    assert m.user_id == BSUID
    assert m.customer_key == m.reply_address == BSUID
    assert m.profile_name == "Pablo"
    assert m.as_turn_text() == "Hi, is the pool open?"


def test_a_message_with_neither_phone_nor_bsuid_is_still_skipped():
    payload = _load("text_username_adopter")
    del payload["entry"][0]["changes"][0]["value"]["messages"][0]["from_user_id"]
    assert parse_webhook(payload) == []


def test_a_reply_to_a_bsuid_goes_in_recipient_not_to():
    message = text_message(BSUID, "Yes, until 10pm.")
    assert message["recipient"] == BSUID
    assert "to" not in message
    assert text_message(USER, "hi")["to"] == USER


@pytest.mark.parametrize("bad", ["us.123", "USA.123", "US.", "US.12-34", "US.12 34"])
def test_only_a_well_formed_bsuid_is_accepted_as_a_recipient(bad):
    with pytest.raises(WhatsAppPayloadError):
        text_message(bad, "hi")


def test_bsuids_are_redacted_like_phone_numbers():
    clean = json.dumps(redacted(_load("text_with_bsuid")))
    assert BSUID not in clean and USER not in clean
