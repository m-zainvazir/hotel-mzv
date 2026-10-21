"""Phase 9.6: a bot with no calendar connected (`booking.provider: "none"`).

Hours are gone from the product, so "no calendar" is a real state now rather
than a simulated one: the booking tools are not bound, and the prompt tells
the model to take the details and hand them to staff.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.brain.prompts.system import render_system_prompt
from app.tenancy.models import TenantConfig
from app.tools.registry import native_tools_for

_BOOKING = {
    "check_availability",
    "book_job",
    "send_confirmation",
    "cancel_booking",
    "reschedule_booking",
}


def _no_calendar(tenant):
    return tenant.model_copy(
        update={"booking": tenant.booking.model_copy(update={"provider": "none"})}
    )


@pytest.mark.parametrize("channel", ["chat", "voice"])
def test_no_booking_tool_is_bound_without_a_calendar(northside, channel):
    names = {t.name for t in native_tools_for(_no_calendar(northside), channel)}
    assert not names & _BOOKING
    assert {"escalate", "is_emergency"} <= names


def test_a_calendar_still_binds_every_booking_tool(northside):
    names = {t.name for t in native_tools_for(northside, "voice")}
    assert _BOOKING <= names


def test_the_prompt_says_to_take_details_and_escalate(northside):
    prompt = render_system_prompt(_no_calendar(northside), channel="voice")
    assert "NO CALENDAR IS CONNECTED" in prompt
    assert "Booking request:" in prompt
    assert "NO CALENDAR" not in render_system_prompt(northside, channel="voice")


def test_an_empty_greeting_still_has_an_opening_line(northside):
    blank = northside.model_copy(update={"greeting": ""})
    assert (
        blank.opening_line
        == f"Hi, thanks for contacting {northside.name}. How can I help you today?"
    )
    assert northside.opening_line == northside.greeting


@pytest.mark.parametrize("path", sorted(Path("content/templates").glob("*.json")))
def test_every_template_starts_with_no_calendar_and_no_hours(path):
    config = TenantConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    assert config.booking.provider == "none"
    assert config.hours == {}
    assert config.persona == ""
