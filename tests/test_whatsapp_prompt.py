"""Phase 9.5 Step 6 — what the prompt says on WhatsApp, and only there."""

from __future__ import annotations

from app.brain.prompts.system import render_system_prompt

RULE = "You are on WhatsApp"


def test_the_whatsapp_rule_appears_only_for_a_whatsapp_chat_turn(hotel):
    assert RULE in render_system_prompt(hotel, channel="chat", surface="whatsapp")
    assert RULE not in render_system_prompt(hotel, channel="chat")
    assert RULE not in render_system_prompt(hotel, channel="voice", surface="whatsapp")


def test_the_whatsapp_rule_reaches_a_pasted_override_prompt(hotel):
    """An override never names ${surface_rule}; auto_append supplies it."""
    pasted = hotel.model_copy(update={"system_prompt_override": "You are Adam at the desk."})
    assert RULE in render_system_prompt(pasted, channel="chat", surface="whatsapp")


def test_placeholder_only_leaves_an_override_alone(hotel):
    pasted = hotel.model_copy(
        update={
            "system_prompt_override": "You are Adam at the desk.",
            "prompt_augmentation": "placeholder_only",
        }
    )
    assert RULE not in render_system_prompt(pasted, channel="chat", surface="whatsapp")


def test_the_caller_line_needs_a_number_and_survives_placeholder_only(hotel):
    pasted = hotel.model_copy(
        update={"system_prompt_override": "Hi.", "prompt_augmentation": "placeholder_only"}
    )
    with_number = render_system_prompt(pasted, caller_number="+923001234567")
    assert "messaging from +923001234567" in with_number
    assert "messaging from" not in render_system_prompt(pasted)


def test_the_shared_template_places_the_rule_beside_the_ui_rule(hotel):
    rendered = render_system_prompt(hotel, channel="chat", surface="whatsapp")
    assert rendered.index("## How this chat looks") < rendered.index(RULE)
    assert rendered.count(RULE) == 1, "rendered in place, never appended a second time"


def test_only_a_bot_with_a_calendar_calls_the_chat_its_booking_confirmation(hotel):
    """Phase 9.6: a no-calendar bot takes the request for staff. Telling it
    "this chat is the booking confirmation" would invite it to call that
    request a confirmed booking."""
    line = "This chat is the booking confirmation"
    no_calendar = hotel.model_copy(
        update={"booking": hotel.booking.model_copy(update={"provider": "none"})}
    )
    assert line in render_system_prompt(hotel, channel="chat", surface="whatsapp")
    prompt = render_system_prompt(no_calendar, channel="chat", surface="whatsapp")
    assert RULE in prompt and line not in prompt
