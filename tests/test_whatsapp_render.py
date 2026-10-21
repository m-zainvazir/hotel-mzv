"""Phase 9.5 Step 5 — one brain turn → WhatsApp payloads (app/channels/whatsapp_render.py).

Pure-function tests over D3's table. Every payload the renderer returns has
already passed `whatsapp_schema`'s validating builders, so "it rendered"
also means "Meta's documented limits hold".
"""

from __future__ import annotations

import pytest

from app.channels.whatsapp_render import (
    APOLOGY,
    DEFAULT_OPTIONS_BODY,
    MORE_OPTIONS_BODY,
    STALE_PREFIX,
    TurnOutput,
    decode_reply_id,
    render_turn,
    split_text,
    to_whatsapp_markdown,
)

TO = "923001234567"


def _reply(label: str, value: str | None = None) -> dict:
    return {
        "type": "reply",
        "label": label,
        "value": value,
        "slug": None,
        "url": None,
        "flow": None,
    }


def _link(label: str, url: str) -> dict:
    return {"type": "link", "label": label, "url": url, "value": None, "slug": None, "flow": None}


def _flow(label: str, flow_id: str) -> dict:
    return {
        "type": "flow",
        "label": label,
        "flow": flow_id,
        "value": None,
        "slug": None,
        "url": None,
    }


def _card(n: int, **kw) -> dict:
    base = {"title": f"Room {n}", "subtitle": "Sea view", "image_url": f"https://x.io/{n}.jpg"}
    return {**base, "buttons": [], "url": None, **kw}


def _interactive(message: dict) -> dict:
    assert message["type"] == "interactive"
    return message["interactive"]


# --- text ------------------------------------------------------------------------


def test_text_only_is_one_text_message(hotel):
    (message,) = render_turn(TurnOutput(text="We open at 7."), hotel, to=TO)
    assert message["type"] == "text"
    assert message["to"] == TO
    assert message["text"]["body"] == "We open at 7."


def test_long_text_splits_on_a_paragraph_boundary(hotel):
    first, second = "a" * 3000, "b" * 3000
    messages = render_turn(TurnOutput(text=f"{first}\n\n{second}"), hotel, to=TO)
    assert [m["text"]["body"] for m in messages] == [first, second]


def test_split_text_never_exceeds_the_limit():
    text = " ".join(["word"] * 3000)
    parts = split_text(text, 4096)
    assert all(len(p) <= 4096 for p in parts)
    assert " ".join(parts).split() == text.split()


# --- reply options -----------------------------------------------------------------


def test_text_plus_up_to_three_options_is_one_reply_button_message(hotel):
    turn = TurnOutput(text="Which room?", actions=[_reply("Deluxe"), _reply("Suite", "the suite")])
    (message,) = render_turn(turn, hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "button"
    assert interactive["body"]["text"] == "Which room?"
    assert [b["reply"] for b in interactive["action"]["buttons"]] == [
        {"id": "r:Deluxe", "title": "Deluxe"},
        {"id": "r:the suite", "title": "Suite"},
    ]


def test_a_flow_button_carries_its_flow_id(hotel):
    (message,) = render_turn(
        TurnOutput(text="Menu", actions=[_flow("Rooms", "rooms-menu")]), hotel, to=TO
    )
    assert _interactive(message)["action"]["buttons"][0]["reply"]["id"] == "f:rooms-menu"


def test_four_to_ten_options_become_a_list(hotel):
    actions = [_reply(f"Option {i}") for i in range(4)]
    (message,) = render_turn(TurnOutput(text="Pick", actions=actions), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "list"
    assert interactive["action"]["button"] == hotel.whatsapp.list_button_label
    assert len(interactive["action"]["sections"][0]["rows"]) == 4


def test_more_than_ten_options_keep_the_first_ten(hotel, caplog):
    actions = [_reply(f"Option {i}") for i in range(12)]
    (message,) = render_turn(TurnOutput(text="Pick", actions=actions), hotel, to=TO)
    rows = _interactive(message)["action"]["sections"][0]["rows"]
    assert [r["title"] for r in rows] == [f"Option {i}" for i in range(10)]
    assert any("showing the first 10" in r.getMessage() for r in caplog.records)


def test_a_long_label_is_cut_with_its_full_text_in_the_description(hotel):
    label = "Deluxe King Room With Sea View"
    actions = [_reply(label), *(_reply(f"Other {i}") for i in range(3))]
    (message,) = render_turn(TurnOutput(text="Pick", actions=actions), hotel, to=TO)
    row = _interactive(message)["action"]["sections"][0]["rows"][0]
    assert len(row["title"]) <= 24 and row["title"].endswith("…")
    assert row["description"] == label
    assert row["id"] == f"r:{label}"  # the reply sent back is never cut short


def test_labels_that_collide_once_cut_fall_back_to_a_list(hotel):
    actions = [_reply("Deluxe King Room Sea View"), _reply("Deluxe King Room Sea Side")]
    (message,) = render_turn(TurnOutput(text="Pick", actions=actions), hotel, to=TO)
    assert _interactive(message)["type"] == "list"


def test_a_body_too_long_for_buttons_uses_a_list(hotel):
    (message,) = render_turn(
        TurnOutput(text="x" * 2000, actions=[_reply("Yes"), _reply("No")]), hotel, to=TO
    )
    interactive = _interactive(message)
    assert interactive["type"] == "list"
    assert interactive["body"]["text"] == "x" * 2000


def test_a_body_too_long_even_for_a_list_goes_first_as_text(hotel):
    messages = render_turn(TurnOutput(text="x" * 5000, actions=[_reply("Yes")]), hotel, to=TO)
    assert [m["type"] for m in messages] == ["text", "text", "interactive"]
    assert _interactive(messages[-1])["body"]["text"] == DEFAULT_OPTIONS_BODY


def test_slots_become_tappable_options_when_the_model_offered_none(hotel):
    turn = TurnOutput(
        text="These are free:",
        slots=[{"label": "Tue 3:00 PM", "start_iso": "x"}, {"label": "Tue 4:00 PM"}],
    )
    (message,) = render_turn(turn, hotel, to=TO)
    buttons = _interactive(message)["action"]["buttons"]
    assert [b["reply"]["title"] for b in buttons] == ["Tue 3:00 PM", "Tue 4:00 PM"]


def test_the_models_own_buttons_win_over_slot_chips(hotel):
    """Live, 2026-10-04: the model offered "1:30pm" / "2:00pm" / "2:30pm" while
    check_availability's chips said "Sunday Oct 4 at 1:30pm"… — merged, every
    time appeared twice in a six-row list."""
    turn = TurnOutput(
        text="Which time works?",
        actions=[_reply("1:30pm", "2026-10-04T13:30"), _reply("2:00pm"), _reply("2:30pm")],
        slots=[{"label": f"Sunday Oct 4 at {t}"} for t in ("1:30pm", "2pm", "2:30pm")],
    )
    (message,) = render_turn(turn, hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "button"
    assert [b["reply"]["title"] for b in interactive["action"]["buttons"]] == [
        "1:30pm",
        "2:00pm",
        "2:30pm",
    ]


# --- links ---------------------------------------------------------------------------


def test_one_link_and_no_options_is_a_cta_button(hotel):
    (message,) = render_turn(
        TurnOutput(text="Here's our menu.", actions=[_link("Menu", "https://x.io/menu")]),
        hotel,
        to=TO,
    )
    interactive = _interactive(message)
    assert interactive["type"] == "cta_url"
    assert interactive["action"]["parameters"] == {
        "display_text": "Menu",
        "url": "https://x.io/menu",
    }


def test_several_links_are_written_into_the_text(hotel):
    turn = TurnOutput(
        text="Both are here.",
        actions=[_link("Menu", "https://x.io/menu"), _link("Map", "https://x.io/map")],
    )
    (message,) = render_turn(turn, hotel, to=TO)
    body = message["text"]["body"]
    assert "Menu: https://x.io/menu" in body and "Map: https://x.io/map" in body


def test_links_beside_options_go_in_the_body_and_options_stay_buttons(hotel):
    turn = TurnOutput(text="Book?", actions=[_link("Menu", "https://x.io/m"), _reply("Yes")])
    (message,) = render_turn(turn, hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "button"
    assert "Menu: https://x.io/m" in interactive["body"]["text"]


# --- cards ---------------------------------------------------------------------------


def test_cards_with_links_become_a_url_carousel(hotel):
    cards = [_card(i, url=f"https://x.io/r/{i}") for i in range(3)]
    (message,) = render_turn(TurnOutput(text="Free tonight:", cards=cards), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "carousel"
    assert interactive["body"]["text"] == "Free tonight:"
    first = interactive["action"]["cards"][0]
    assert first["body"]["text"] == "*Room 0*\nSea view"
    assert first["action"]["parameters"]["url"] == "https://x.io/r/0"


def test_cards_with_uneven_reply_buttons_use_the_smallest_common_count(hotel):
    cards = [
        _card(0, buttons=[_reply("Book 0"), _reply("Info 0")]),
        _card(1, buttons=[_reply("Book 1")]),
    ]
    (message,) = render_turn(TurnOutput(cards=cards), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["body"]["text"] == DEFAULT_OPTIONS_BODY
    assert [len(c["action"]["buttons"]) for c in interactive["action"]["cards"]] == [1, 1]


def test_the_same_reply_on_two_cards_is_disambiguated_by_card(hotel):
    cards = [_card(0, buttons=[_reply("Book")]), _card(1, buttons=[_reply("Book")])]
    (message,) = render_turn(TurnOutput(cards=cards), hotel, to=TO)
    ids = [
        c["action"]["buttons"][0]["quick_reply"]["id"]
        for c in _interactive(message)["action"]["cards"]
    ]
    assert ids == ["r:Book Room 0", "r:Book Room 1"]


def test_cards_a_carousel_cannot_hold_degrade_to_a_list(hotel):
    cards = [_card(0, url="https://x.io/0"), _card(1, image_url=None, url="https://x.io/1")]
    (message,) = render_turn(TurnOutput(text="Rooms:", cards=cards), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "button"  # two titles fit as buttons
    assert [b["reply"]["title"] for b in interactive["action"]["buttons"]] == ["Room 0", "Room 1"]


def test_one_card_with_replies_is_buttons_under_its_image(hotel):
    card = _card(0, buttons=[_reply("Book it")])
    (message,) = render_turn(TurnOutput(text="Our best room:", cards=[card]), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["header"] == {"type": "image", "image": {"link": "https://x.io/0.jpg"}}
    assert interactive["body"]["text"] == "Our best room:\n\n*Room 0*\nSea view"


def test_one_card_with_a_link_is_a_cta_under_its_image(hotel):
    (message,) = render_turn(TurnOutput(cards=[_card(0, url="https://x.io/r")]), hotel, to=TO)
    interactive = _interactive(message)
    assert interactive["type"] == "cta_url"
    assert interactive["header"]["image"]["link"] == "https://x.io/0.jpg"


def test_cards_plus_other_options_send_the_options_after(hotel):
    cards = [_card(i, url=f"https://x.io/{i}") for i in range(2)]
    messages = render_turn(
        TurnOutput(text="Rooms:", cards=cards, actions=[_reply("Talk to staff")]), hotel, to=TO
    )
    assert [_interactive(m)["type"] for m in messages] == ["carousel", "button"]
    assert _interactive(messages[1])["body"]["text"] == MORE_OPTIONS_BODY


# --- handoff, errors, staleness ---------------------------------------------------


def test_a_handoff_appends_the_staff_number_once(hotel):
    turn = TurnOutput(text="I've told the team.", handoff={"destination": "+92 300 1112223"})
    (message,) = render_turn(turn, hotel, to=TO)
    assert message["text"]["body"].endswith("on +92 300 1112223.")
    already = TurnOutput(text="Call +923001112223.", handoff={"destination": "+92 300 1112223"})
    (message,) = render_turn(already, hotel, to=TO)
    assert message["text"]["body"] == "Call +923001112223."


def test_a_failed_turn_sends_the_apology_never_the_error(hotel):
    (message,) = render_turn(TurnOutput(text="half an answ", failed=True), hotel, to=TO)
    assert message["text"]["body"] == APOLOGY


def test_an_empty_turn_still_answers(hotel):
    (message,) = render_turn(TurnOutput(), hotel, to=TO)
    assert message["text"]["body"] == APOLOGY


def test_a_late_reply_says_so(hotel):
    (message,) = render_turn(TurnOutput(text="We're open."), hotel, to=TO, stale=True)
    assert message["text"]["body"] == STALE_PREFIX + "We're open."


# --- markdown and reply ids -------------------------------------------------------


@pytest.mark.parametrize(
    ("markdown", "whatsapp"),
    [
        ("**Checkout** is at 11", "*Checkout* is at 11"),
        ("__Checkout__ is at 11", "*Checkout* is at 11"),
        ("It's *really* close", "It's _really_ close"),
        ("**bold** and *italic*", "*bold* and _italic_"),
        ("## Rooms", "*Rooms*"),
        ("* one\n* two", "- one\n- two"),
        ("See [our menu](https://x.io/m)", "See our menu: https://x.io/m"),
        ("5 * 3 * 2 = 30", "5 * 3 * 2 = 30"),
        ("snake_case_name stays", "snake_case_name stays"),
    ],
)
def test_markdown_becomes_whatsapp_formatting(markdown, whatsapp):
    assert to_whatsapp_markdown(markdown) == whatsapp


@pytest.mark.parametrize(
    ("reply_id", "title", "expected"),
    [
        ("f:rooms-menu", "Rooms", ("Rooms", "flow:rooms-menu")),
        ("r:the suite", "Suite", ("the suite", None)),
        ("Unsubscribe", "Unsubscribe", ("Unsubscribe", None)),  # template payload
        (None, "Hi", ("Hi", None)),
        ("r:", "Blank", ("Blank", None)),
    ],
)
def test_decode_reply_id(reply_id, title, expected):
    assert decode_reply_id(reply_id, title) == expected


def test_every_rendered_id_round_trips_through_decode(hotel):
    actions = [_reply("Deluxe", "the deluxe room"), _flow("Menu", "main-menu")]
    (message,) = render_turn(TurnOutput(text="Pick", actions=actions), hotel, to=TO)
    decoded = [
        decode_reply_id(b["reply"]["id"], b["reply"]["title"])
        for b in _interactive(message)["action"]["buttons"]
    ]
    assert decoded == [("the deluxe room", None), ("Menu", "flow:main-menu")]
