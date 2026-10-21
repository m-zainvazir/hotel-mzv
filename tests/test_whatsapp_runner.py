"""Phase 9.5 Step 4 — the WhatsApp conversation runner (app/channels/whatsapp_turns.py).

Driven end to end through the real brain with the scripted model: an
inbound message goes in through `accept`, Meta's API is stubbed at
`whatsapp_api.send` / `mark_read_typing`, and the test reads exactly what
would have been sent.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

import app.channels.whatsapp_api as api
import app.channels.whatsapp_turns as turns
from app.channels.whatsapp_api import WhatsAppSendError
from app.channels.whatsapp_render import APOLOGY, STALE_PREFIX
from app.channels.whatsapp_schema import parse_webhook
from app.tenancy.loader import WhatsAppRoute, resolve_whatsapp_number
from app.tenancy.models import FlowNode, TenantLink, WhatsAppSettings
from tests.conftest import ai, tool_config

FIXTURES = Path(__file__).parent / "fixtures" / "whatsapp"
PNID = "106540352242922"
USER = "16505551234"


@pytest.fixture
def meta(monkeypatch):
    """Stub Meta: record every read receipt and send, in order."""
    log: list[tuple[str, object]] = []

    async def _send(tenant, message, *, client=None):
        log.append(("send", message))
        return f"wamid.OUT_{len(log)}"

    async def _read(tenant, message_id, *, typing=True, client=None):
        log.append(("read", message_id))

    monkeypatch.setattr(api, "send", _send)
    monkeypatch.setattr(api, "mark_read_typing", _read)
    return log


def _sent(log) -> list[dict]:
    return [payload for kind, payload in log if kind == "send"]


def _bodies(log) -> list[str]:
    out = []
    for message in _sent(log):
        if message["type"] == "text":
            out.append(message["text"]["body"])
        else:
            out.append(message["interactive"]["body"]["text"])
    return out


@pytest.fixture
def bot(northside, override_tenant):
    """northside-plumbing (stub calendar, pinned by conftest) on a WhatsApp number."""

    def _install(**whatsapp):
        settings = {"enabled": True, "phone_number_id": PNID, **whatsapp}
        tenant = northside.model_copy(update={"whatsapp": WhatsAppSettings(**settings)})
        override_tenant(tenant)
        return tenant

    return _install


def _message(text: str = "hi", *, message_id: str = "wamid.IN_1", age: float = 0.0, **raw):
    """A real parsed InboundMessage, built from the text fixture."""
    payload = json.loads((FIXTURES / "text.json").read_text(encoding="utf-8"))
    msg = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    msg.update({"id": message_id, "timestamp": str(int(time.time() - age)), "text": {"body": text}})
    msg.update(raw)
    (parsed,) = parse_webhook(payload)
    return parsed


def _route() -> WhatsAppRoute:
    return resolve_whatsapp_number(PNID)


async def test_a_message_gets_read_typing_then_one_reply(bot, meta, scripted):
    bot()
    model = scripted(ai("We're open 8am to 6pm."))
    turns.accept(_route(), _message("are you open today?"))
    await turns.wait_idle()

    assert meta[0] == ("read", "wamid.IN_1"), "the ticks + typing go out before the turn"
    assert _bodies(meta) == ["We're open 8am to 6pm."]
    assert _sent(meta)[0]["to"] == USER
    # D1: brain channel "chat" — the chat-only tools are still bound...
    assert {"offer_actions", "offer_cards"} <= set(model.bound_tool_names)
    # ...and the prompt knows it's on WhatsApp and who it's talking to.
    system = model.seen_prompts[0][0].content
    assert "You are on WhatsApp" in system
    assert f"messaging from +{USER}" in system


async def test_a_burst_of_messages_is_one_turn(bot, meta, scripted):
    bot()
    model = scripted(ai("Sure — what day suits you?"))
    route = _route()
    for i, text in enumerate(["hi", "i want to book", "a plumber"]):
        turns.accept(route, _message(text, message_id=f"wamid.IN_{i}"))
    await turns.wait_idle()
    assert len(model.seen_prompts) == 1
    assert model.seen_prompts[0][-1].content == "hi\ni want to book\na plumber"
    assert len(_sent(meta)) == 1


async def test_messages_arriving_mid_turn_are_coalesced_into_the_next(
    bot, meta, scripted, monkeypatch
):
    bot()
    model = scripted(ai("First answer."), ai("Second answer."))
    gate = asyncio.Event()
    in_flight = asyncio.Event()

    async def _slow_send(tenant, message, *, client=None):
        # Held at the first reply's send: the turn is provably still running.
        if not in_flight.is_set():
            in_flight.set()
            await gate.wait()
        meta.append(("send", message))
        return "wamid.OUT"

    monkeypatch.setattr(api, "send", _slow_send)
    route = _route()
    turns.accept(route, _message("first", message_id="wamid.IN_1"))
    await asyncio.wait_for(in_flight.wait(), timeout=10)
    turns.accept(route, _message("second", message_id="wamid.IN_2"))
    turns.accept(route, _message("third", message_id="wamid.IN_3"))
    gate.set()
    await turns.wait_idle()

    asked = [prompt[-1].content for prompt in model.seen_prompts]
    assert asked == ["first", "second\nthird"]
    assert _bodies(meta) == ["First answer.", "Second answer."]


async def test_a_flow_button_replays_the_flow_with_no_model_request(bot, meta, scripted):
    tenant = bot()
    flows = [FlowNode(id="menu", say="How can I help?", buttons=["book", "hours"])]
    links = [
        TenantLink(slug="book", label="Book a visit", type="reply"),
        TenantLink(slug="hours", label="Opening hours", type="reply"),
    ]
    from app.tenancy import loader

    flowed = tenant.model_copy(update={"flows": flows, "links": links})
    loader.set_repository(_SingleRepo(flowed))
    model = scripted()  # zero responses: any model call fails the test

    tap = _message(message_id="wamid.TAP_1")
    tap = type(tap)(**{**tap.__dict__, "kind": "reply", "reply_id": "f:menu", "text": "Menu"})
    turns.accept(_route(), tap)
    await turns.wait_idle()

    assert model.seen_prompts == []
    (message,) = _sent(meta)
    assert message["interactive"]["body"]["text"] == "How can I help?"
    titles = [b["reply"]["title"] for b in message["interactive"]["action"]["buttons"]]
    assert titles == ["Book a visit", "Opening hours"]


class _SingleRepo:
    def __init__(self, tenant):
        self.tenant = tenant

    def get(self, tenant_id):
        return self.tenant

    def list_ids(self):
        return [self.tenant.tenant_id]

    def find_by_phone(self, _):
        return None

    def find_by_widget_key(self, _):
        return None

    def find_by_assistant_id(self, _):
        return None


async def test_a_tap_is_never_merged_with_typed_text(bot, meta, scripted):
    bot()
    model = scripted(ai("one"), ai("two"), ai("three"))
    route = _route()
    tap = _message(message_id="wamid.TAP")
    tap = type(tap)(**{**tap.__dict__, "kind": "reply", "reply_id": "r:Yes please", "text": "Yes"})
    turns.accept(route, _message("before", message_id="wamid.A"))
    turns.accept(route, tap)
    turns.accept(route, _message("after", message_id="wamid.B"))
    await turns.wait_idle()
    assert [p[-1].content for p in model.seen_prompts] == ["before", "Yes please", "after"]


async def test_a_voice_note_gets_the_fixed_reply_and_no_model_call(bot, meta, scripted):
    bot()
    model = scripted()
    voice = _message(message_id="wamid.VOICE")
    voice = type(voice)(
        **{**voice.__dict__, "type": "audio", "kind": "media", "text": None, "voice": True}
    )
    turns.accept(_route(), voice)
    await turns.wait_idle()
    assert model.seen_prompts == []
    assert _bodies(meta) == [turns.VOICE_NOTE_REPLY]


async def test_a_reaction_is_ignored_entirely(bot, meta, scripted):
    bot()
    scripted()
    reaction = _message(message_id="wamid.R")
    reaction = type(reaction)(
        **{**reaction.__dict__, "type": "reaction", "kind": "reaction", "text": None}
    )
    turns.accept(_route(), reaction)
    await turns.wait_idle()
    assert meta == []


async def test_an_unsupported_message_gets_the_fixed_reply(bot, meta, scripted):
    bot()
    scripted()
    odd = _message(message_id="wamid.U")
    odd = type(odd)(**{**odd.__dict__, "type": "unsupported", "kind": "unsupported", "text": None})
    turns.accept(_route(), odd)
    await turns.wait_idle()
    assert _bodies(meta) == [turns.UNSUPPORTED_REPLY]


async def test_a_late_delivery_apologises_and_an_ancient_one_is_dropped(bot, meta, scripted):
    bot()
    scripted(ai("Yes, we're open."))
    turns.accept(_route(), _message("open now?", message_id="wamid.LATE", age=15 * 60))
    turns.accept(_route(), _message("hello?", message_id="wamid.OLD", age=24 * 3600))
    await turns.wait_idle()
    assert _bodies(meta) == [STALE_PREFIX + "Yes, we're open."]


async def test_a_brain_error_event_sends_the_apology_not_the_error(bot, meta, monkeypatch):
    """The brain retries a failing model itself (reason.py's fallback line), so
    what reaches this adapter is its terminal `error` event — whose text is
    `str(exc)` and must never reach the customer."""
    bot()

    async def _failing(**_kwargs):
        from app.brain.events import BrainEvent

        yield BrainEvent("token", "half an ans")
        yield BrainEvent("error", "psycopg.OperationalError: password=hunter2")

    monkeypatch.setattr(turns, "stream_turn", _failing)
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    assert _bodies(meta) == [APOLOGY]


async def test_a_turn_that_runs_too_long_gets_the_apology(bot, meta, monkeypatch):
    bot()

    async def _stuck(**_kwargs):
        await asyncio.sleep(10)
        yield  # pragma: no cover

    monkeypatch.setattr(turns, "stream_turn", _stuck)
    monkeypatch.setattr(turns, "TURN_TIMEOUT_SECONDS", 0.05)
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    assert _bodies(meta) == [APOLOGY]


async def test_a_transient_send_failure_is_retried_once(bot, meta, scripted, monkeypatch):
    bot()
    scripted(ai("Hello!"))
    attempts: list[int] = []

    async def _flaky(tenant, message, *, client=None):
        attempts.append(1)
        if len(attempts) == 1:
            raise WhatsAppSendError("throughput", category="retry")
        meta.append(("send", message))
        return "wamid.OUT"

    monkeypatch.setattr(api, "send", _flaky)
    monkeypatch.setattr(turns, "_RETRY_SECONDS", 0)
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    assert len(attempts) == 2
    assert _bodies(meta) == ["Hello!"]


async def test_a_permanent_send_failure_stops_the_rest_of_the_reply(
    bot, meta, scripted, monkeypatch
):
    bot()
    scripted(ai("a" * 3000 + "\n\n" + "b" * 3000))  # renders as two text messages
    attempts: list[int] = []

    async def _closed(tenant, message, *, client=None):
        attempts.append(1)
        raise WhatsAppSendError("window closed", category="window_closed")

    monkeypatch.setattr(api, "send", _closed)
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    assert len(attempts) == 1, "never send the second half of a reply whose first half failed"


async def test_a_read_receipt_failure_never_costs_the_reply(bot, meta, scripted, monkeypatch):
    bot()
    scripted(ai("Still here."))

    async def _broken(*_a, **_k):
        raise WhatsAppSendError("nope")

    monkeypatch.setattr(api, "mark_read_typing", _broken)
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    assert _bodies(meta) == ["Still here."]


async def test_the_reply_never_waits_for_the_read_receipt(bot, meta, scripted, monkeypatch):
    """The blue ticks are a round trip to Meta; the reply never needed them first."""
    bot()
    scripted(ai("Right away."))
    receipt_released = asyncio.Event()

    async def _hung_read(tenant, message_id, *, typing=True, client=None):
        await receipt_released.wait()

    monkeypatch.setattr(api, "mark_read_typing", _hung_read)
    turns.accept(_route(), _message("hi"))
    for _ in range(500):
        if _sent(meta):
            break
        await asyncio.sleep(0.01)
    assert _bodies(meta) == ["Right away."], "sent while the read receipt was still pending"
    receipt_released.set()
    await turns.wait_idle()


async def test_transcript_writes_are_off_the_reply_path_and_still_in_order(
    bot, meta, scripted, monkeypatch
):
    """A slow Supabase never delays the reply, and the session row still lands
    before the messages that reference it."""
    bot()
    scripted(ai("Hello there."))
    from app.db.factory import get_store

    store = get_store()
    order: list[str] = []
    store_released = asyncio.Event()
    real_start, real_record = store.astart_chat_session, store.arecord_chat_message

    async def _slow_start(session):
        await store_released.wait()
        order.append("session")
        await real_start(session)

    async def _record(message):
        order.append(message.role)
        await real_record(message)

    monkeypatch.setattr(store, "astart_chat_session", _slow_start)
    monkeypatch.setattr(store, "arecord_chat_message", _record)
    turns.accept(_route(), _message("hi"))
    for _ in range(500):
        if _sent(meta):
            break
        await asyncio.sleep(0.01)
    assert _bodies(meta) == ["Hello there."], "replied while the store was still stuck"
    assert order == [], "nothing is written ahead of the session row"
    store_released.set()
    await turns.wait_idle()
    assert order == ["session", "user", "assistant"]


async def test_every_turn_logs_its_timings_without_content(bot, meta, scripted, caplog):
    bot()
    scripted(ai("We open at eight."))
    with caplog.at_level("INFO", logger="app.channels.whatsapp_turns"):
        turns.accept(_route(), _message("when do you open?"))
        await turns.wait_idle()
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("WhatsApp turn")]
    assert "bot=northside-plumbing in=1 brain=" in line
    assert "llm_requests=1" in line and "first_token=" in line and "total=" in line
    assert "open" not in line and USER not in line, "no content, no customer identifiers"


async def test_the_per_customer_cap_sends_one_notice_then_silence(bot, meta, scripted):
    bot(max_turns_per_user_per_hour=2)
    scripted(ai("one"), ai("two"))
    route = _route()
    for i in range(5):
        turns.accept(route, _message(f"m{i}", message_id=f"wamid.C{i}"))
        await turns.wait_idle()
    assert _bodies(meta) == ["one", "two", turns.RATE_NOTICE]


async def test_a_moved_number_is_not_answered_yet(bot, meta, scripted):
    tenant = bot()
    scripted()
    turns.accept(WhatsAppRoute(tenant=tenant, kind="moved"), _message("hi"))
    await turns.wait_idle()
    assert meta == []


async def test_the_conversation_is_recorded_as_a_whatsapp_transcript(bot, meta, scripted):
    bot()
    scripted(ai("Hello there."))
    turns.accept(_route(), _message("hi"))
    await turns.wait_idle()
    from app.db.factory import get_store

    store = get_store()
    (session,) = store.list_chat_sessions("northside-plumbing")
    assert session.origin == "whatsapp"
    messages = store.list_chat_messages("northside-plumbing", session.id)
    assert [(m.role, m.content) for m in messages] == [
        ("user", "hi"),
        ("assistant", "Hello there."),
    ]


async def test_one_customer_keeps_one_thread_across_turns(bot, meta, scripted):
    bot()
    model = scripted(ai("Hi! What's your name?"), ai("Nice to meet you, Sam."))
    route = _route()
    turns.accept(route, _message("hi", message_id="wamid.T1"))
    await turns.wait_idle()
    turns.accept(route, _message("I'm Sam", message_id="wamid.T2"))
    await turns.wait_idle()
    second = model.seen_prompts[1]
    assert any(getattr(m, "content", "") == "hi" for m in second), "turn 2 must see turn 1"


async def test_drain_lets_a_slow_turn_finish_and_cancels_a_stuck_one(
    bot, meta, monkeypatch, caplog
):
    bot()

    async def _slow(**_kwargs):
        await asyncio.sleep(0.05)
        from app.brain.events import BrainEvent

        yield BrainEvent("token", "done")

    monkeypatch.setattr(turns, "stream_turn", _slow)
    turns.accept(_route(), _message("hi"))
    await turns.drain(timeout=2)
    assert _bodies(meta) == ["done"]

    async def _stuck(**_kwargs):
        await asyncio.sleep(10)
        yield  # pragma: no cover

    monkeypatch.setattr(turns, "stream_turn", _stuck)
    turns.accept(_route(), _message("again", message_id="wamid.IN_9"))
    await asyncio.sleep(0)
    await turns.drain(timeout=0.05)
    assert any("replies are lost" in r.getMessage() for r in caplog.records)


# --- the recorded channel and the known caller number (Step 6) ---------------------


async def test_a_whatsapp_escalation_is_recorded_as_whatsapp_with_the_customers_number(northside):
    from app.db.factory import get_store
    from app.tools.messaging_tools import escalate

    config = tool_config("northside-plumbing")
    config["configurable"].update({"surface": "whatsapp", "caller_number": "+923001234567"})
    await escalate.ainvoke({"reason": "Non-urgent: billing question"}, config=config)
    (escalation,) = get_store().list_escalations("northside-plumbing")
    assert escalation.channel == "whatsapp"
    assert escalation.callback_number == "+923001234567"


async def test_a_widget_escalation_is_still_recorded_as_chat(northside):
    from app.db.factory import get_store
    from app.tools.messaging_tools import escalate

    await escalate.ainvoke({"reason": "help"}, config=tool_config("northside-plumbing"))
    (escalation,) = get_store().list_escalations("northside-plumbing")
    assert escalation.channel == "chat"


# --- customers with no phone number (WhatsApp usernames, BSUID) ----------------------

BSUID = "US.13491208655302741918"


def _fixture_message(name: str):
    payload = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = str(int(time.time()))
    (parsed,) = parse_webhook(payload)
    return parsed


async def test_a_username_adopter_gets_a_reply_addressed_to_their_bsuid(bot, meta, scripted):
    bot()
    model = scripted(ai("Yes, the pool is open until 9pm."))
    turns.accept(_route(), _fixture_message("text_username_adopter"))
    await turns.wait_idle()
    (message,) = _sent(meta)
    assert message["recipient"] == BSUID and "to" not in message
    system = model.seen_prompts[0][0].content
    assert "messaging from" not in system, "never hand the model a BSUID as a phone number"


async def test_one_customer_is_one_conversation_whether_or_not_meta_shares_the_number(
    bot, meta, scripted
):
    """Keyed by BSUID: a customer whose number appears or disappears between
    messages (Meta's 30-day rule) stays in the same thread."""
    bot()
    model = scripted(ai("Hi Pablo!"), ai("Room 204 is free."))
    turns.accept(_route(), _fixture_message("text_username_adopter"))
    await turns.wait_idle()
    turns.accept(_route(), _fixture_message("text_with_bsuid"))
    await turns.wait_idle()
    second = model.seen_prompts[1]
    assert any(getattr(m, "content", "") == "Hi, is the pool open?" for m in second)
    # Once Meta shares the number, replies go to it, and the model is told it.
    assert _sent(meta)[1]["to"] == USER
    assert f"messaging from +{USER}" in second[0].content
