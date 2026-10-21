"""The model's own buttons win over check_availability's slot chips — on every channel.

Found live on WhatsApp (2026-10-04): the model offered "1:30pm" / "2:00pm" /
"2:30pm" as buttons while the tool's chips said "Sunday Oct 4 at 1:30pm"…, and
both reached the customer — every time twice. The web widget renders both
event types on one message too, so the fix lives in `stream_turn`, where both
channels get their events: chips are held to the end of the turn and dropped
when real buttons were offered.
"""

from __future__ import annotations

from app.brain.runner import stream_turn
from tests.conftest import ai


async def _events(**kwargs) -> list:
    return [event async for event in stream_turn(**kwargs)]


async def test_slot_chips_still_reach_the_channel_when_the_model_offers_no_buttons(scripted, hotel):
    scripted(
        ai("", [{"name": "check_availability", "args": {"service": "room-reservation"}}]),
        ai("Here's what's free."),
    )
    events = await _events(text="room tonight?", tenant_id=hotel.tenant_id, session_id="chips-1")
    types = [e.type for e in events]
    assert types.count("suggestions") == 1
    assert types.index("suggestions") < types.index("final")


async def test_the_models_own_buttons_suppress_the_slot_chips(scripted, hotel):
    scripted(
        ai("", [{"name": "check_availability", "args": {"service": "room-reservation"}}]),
        ai(
            "Which time suits you?",
            [
                {
                    "name": "offer_actions",
                    "args": {
                        "buttons": [
                            {"label": "Sun 4 Oct, 1:30pm", "reply": "1:30pm please"},
                            {"label": "Sun 4 Oct, 2pm", "reply": "2pm please"},
                        ]
                    },
                }
            ],
        ),
    )
    events = await _events(text="room tonight?", tenant_id=hotel.tenant_id, session_id="chips-2")
    types = [e.type for e in events]
    assert "suggestions" not in types, "the same times must not be offered twice"
    (actions,) = [e for e in events if e.type == "actions"]
    assert [a["label"] for a in actions.data["actions"]] == ["Sun 4 Oct, 1:30pm", "Sun 4 Oct, 2pm"]


async def test_voice_is_unaffected(scripted, hotel):
    """Voice never renders chips; the rule must not change what it hears."""
    scripted(
        ai("", [{"name": "check_availability", "args": {"service": "room-reservation"}}]),
        ai("We have one thirty or two."),
    )
    events = await _events(
        text="room tonight?", tenant_id=hotel.tenant_id, session_id="chips-3", channel="voice"
    )
    spoken = "".join(e.text for e in events if e.type in ("token", "acknowledgement"))
    assert "one thirty or two" in spoken
