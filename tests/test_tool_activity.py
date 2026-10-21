"""`ui.show_tool_calls`: the tool-call visual on chat and voice.

The weight-bearing property is what it must NOT carry — tool arguments and
results hold guest names, phone numbers and SQL — so most of these assert on
absence, not presence.
"""

from __future__ import annotations

import json

from app.brain.events import BrainEvent
from app.brain.tool_activity import shows_tool_calls, tool_activity
from app.channels.chat import _events
from app.tenancy.models import McpServerConfig


def _with(tenant, *, mode="both", provider=None, servers=None):
    update = {"ui": tenant.ui.model_copy(update={"show_tool_calls": mode})}
    if provider:
        update["booking"] = tenant.booking.model_copy(update={"provider": provider})
    if servers is not None:
        update["mcp_servers"] = servers
    return tenant.model_copy(update=update)


def _start(name, **args):
    return BrainEvent("tool_start", tool=name, data=args)


def _done(name, text="ok"):
    return BrainEvent("tool_result", tool=name, text=text)


class TestSetting:
    def test_off_by_default(self, hotel):
        assert hotel.ui.show_tool_calls == "none"
        assert not shows_tool_calls(hotel, "chat")
        assert not shows_tool_calls(hotel, "voice")

    def test_each_mode(self, hotel):
        assert shows_tool_calls(_with(hotel, mode="chat"), "chat")
        assert not shows_tool_calls(_with(hotel, mode="chat"), "voice")
        assert shows_tool_calls(_with(hotel, mode="voice"), "voice")
        assert shows_tool_calls(_with(hotel, mode="both"), "chat")
        assert shows_tool_calls(_with(hotel, mode="both"), "voice")


class TestPayload:
    def test_an_mcp_sql_call_shows_only_the_function_name(self, hotel):
        tenant = _with(hotel, servers=[McpServerConfig(name="workorders", url="https://x/mcp")])
        starts: dict = {}
        shown = tool_activity(
            _start("workorders_execute_sql", query="select public.lookup_room('204', 'Brooks');"),
            tenant,
            started_at=starts,
            now=10.0,
        )

        assert shown == {
            "phase": "start",
            "name": "execute_sql",
            "via": "workorders MCP",
            "detail": "lookup_room",
        }
        assert "Brooks" not in json.dumps(shown) and "204" not in json.dumps(shown)

    def test_a_result_reports_duration_and_never_the_output(self, hotel):
        tenant = _with(hotel, provider="mcp_calcom")
        starts: dict = {}
        tool_activity(
            _start("book_job", customer_phone="+923001110204"), tenant, started_at=starts, now=1.0
        )
        done = tool_activity(
            _done("book_job", "BOOKED job_id=job_1 for Daniel Brooks"),
            tenant,
            started_at=starts,
            now=2.25,
        )

        assert done == {
            "phase": "done",
            "name": "book_job",
            "via": "Cal.com MCP",
            "ok": True,
            "ms": 1250,
        }
        assert "Brooks" not in json.dumps(done)

    def test_an_error_result_is_marked_failed(self, hotel):
        starts: dict = {}
        tool_activity(_start("check_availability"), hotel, started_at=starts, now=0.0)
        done = tool_activity(
            _done("check_availability", "ERROR: the calendar is down"),
            hotel,
            started_at=starts,
            now=1.0,
        )
        assert done["ok"] is False

    def test_presentation_tools_are_hidden(self, hotel):
        for name in ("offer_actions", "offer_cards", "start_flow"):
            assert tool_activity(_start(name), hotel, started_at={}, now=0.0) is None

    def test_spoken_events_are_never_tool_activity(self, hotel):
        assert tool_activity(BrainEvent("token", "hi"), hotel, started_at={}, now=0.0) is None


async def _stream(events, tenant):
    async def turn():
        for event in events:
            yield event

    frames = [frame async for frame in _events(turn(), tools_for=tenant)]
    return [json.loads(f[6:]) for f in frames if f.startswith("data: {")]


class TestChatStream:
    async def test_tool_events_stay_internal_when_off(self, hotel):
        sent = await _stream([_start("check_availability"), _done("check_availability")], None)
        assert sent == []

    async def test_a_sanitized_tool_frame_is_sent_when_on(self, hotel):
        tenant = _with(hotel, mode="chat")
        sent = await _stream(
            [
                _start("check_availability", earliest_iso="2026-10-01T09:00"),
                _done("check_availability", "9am, 9:30am"),
                BrainEvent("token", "We have 9am."),
            ],
            tenant,
        )

        assert [frame["type"] for frame in sent] == ["tool", "tool", "token"]
        assert sent[0]["data"]["phase"] == "start"
        assert sent[1]["data"]["phase"] == "done"
        # Raw args/results never reach the browser.
        assert "2026-10-01" not in json.dumps(sent[:2])
        assert "9:30am" not in json.dumps(sent[:2])
