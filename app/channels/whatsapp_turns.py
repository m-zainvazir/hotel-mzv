"""The WhatsApp conversation runner (Phase 9.5, Step 4).

`accept(route, message)` is the one call the webhook route makes per inbound
message, and it RETURNS IMMEDIATELY: Meta treats a slow webhook as a failed
delivery and retries it, so the route never waits on the brain
(plans/phase9.5-whatsapp-deployment.md, D2). Everything else happens in a
background task per conversation:

1. **One turn at a time per conversation** — `(bot, customer)`. Messages that
   arrive while a turn is running are buffered and, when it ends,
   **coalesced into the next turn**: people type "hi" / "i want to book" /
   "tomorrow" as three messages, and answering each separately costs three
   billable replies and reads like a bot. A button tap (a postback) is never
   merged — it always runs alone, in order.
2. **Read receipt + "typing…" first** — WhatsApp's acknowledge-then-act. The
   brain still emits its `acknowledgement` event; this adapter drops it, since
   a "let me check" message would cost a billable send and might arrive
   after the answer (D3).
3. **`stream_turn(channel="chat", surface="whatsapp")`** — the brain channel
   stays "chat" (D1), so buttons, cards, flows and postbacks all work.
4. **Render and send** (`whatsapp_render`), retrying a transient failure once.

The trade-off, stated plainly: at-most-once on a crash. Meta got its 200 the
moment the message arrived and will not retry, so a turn killed mid-flight
loses its reply. `drain()` (awaited by `lifespan` on shutdown) is the
mitigation: a graceful redeploy finishes in-flight turns first.

Process-local state, consistent with the single-replica constraint
(CLAUDE.md). Sessions live in memory until Step 7 gives them a durable
lookup, so a restart starts each customer on a fresh thread — acceptable
because the checkpointer prunes threads at 48h anyway.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field

from app.brain.runner import stream_turn
from app.channels import whatsapp_api as api
from app.channels.ratelimit import _hit
from app.channels.whatsapp_api import WhatsAppSendError
from app.channels.whatsapp_render import APOLOGY, TurnOutput, decode_reply_id, render_turn
from app.channels.whatsapp_schema import InboundMessage, text_message
from app.channels.whatsapp_tokens import WhatsAppNotConnectedError
from app.db.factory import get_store
from app.db.models import ChatMessage, ChatSession
from app.tenancy.loader import WhatsAppRoute, get_tenant_config
from app.tenancy.models import TenantConfig
from app.tenancy.repository import TenantNotFoundError
from app.tenancy.secrets import TenantSecretError

logger = logging.getLogger(__name__)

#: Fixed, model-free replies. Each one costs a send, so each is sent once
#: per message (never in a loop) and only where silence would read as broken.
VOICE_NOTE_REPLY = "I can't listen to voice notes here yet. Could you type your message instead?"
UNSUPPORTED_REPLY = "I can only read text messages here. Could you type that instead?"
RATE_NOTICE = "You're sending messages quite fast. Give me a few minutes, then try again."

#: A turn that hasn't finished by now gets the apology instead.
TURN_TIMEOUT_SECONDS = 60.0
#: Meta replays undelivered webhooks for up to 7 days after an outage; a
#: free-form reply is only allowed inside 24h of the customer's message.
MAX_MESSAGE_AGE_SECONDS = 23 * 3600
#: Meta: pair rate limit (131056) — "Wait and retry". Other transient errors
#: get a short pause.
_PAIR_RATE_RETRY_SECONDS = 6.0
_RETRY_SECONDS = 1.0


@dataclass
class _Item:
    message_id: str
    text: str
    postback: str | None = None
    #: Send `text` verbatim — no brain turn (voice note, unsupported, caps).
    fixed: bool = False
    stale: bool = False
    #: Runs as its own turn, never merged: a button tap is a choice, not a
    #: line of typing ("before" + a tapped "Yes please" is not one sentence).
    discrete: bool = False
    #: When it reached us — the start of the customer's wait, for the timing log.
    received_at: float = field(default_factory=time.monotonic)


@dataclass
class _Conversation:
    tenant_id: str
    #: The customer's durable identity — their BSUID, else phone number
    #: (`InboundMessage.customer_key`). Keys the queue, caps and session.
    key: str
    #: Where replies go: phone number when Meta shares it, else the BSUID.
    address: str
    #: The customer's phone number, when known — None for a username adopter.
    phone: str | None = None
    pending: list[_Item] = field(default_factory=list)
    running: bool = False
    session_id: str | None = None
    last_activity: float = 0.0
    rate_noticed_until: float = 0.0
    #: The tail of this conversation's transcript-write queue (see `_persist`).
    writes: asyncio.Task | None = None


_conversations: dict[tuple[str, str], _Conversation] = {}
#: Strong references: the event loop only keeps weak ones, and a task with
#: no other owner can be garbage-collected mid-turn.
_tasks: set[asyncio.Task] = set()
_daily_cap_logged: dict[str, float] = {}


def accept(route: WhatsAppRoute, message: InboundMessage) -> None:
    """Take ownership of one inbound message. Never blocks, never raises."""
    try:
        _accept(route, message)
    except Exception:  # noqa: BLE001 — the route's 200 must not depend on this
        logger.exception("WhatsApp: failed to accept a message for bot %s", route.tenant.tenant_id)


def _accept(route: WhatsAppRoute, message: InboundMessage) -> None:
    tenant = route.tenant
    if route.kind == "moved":
        # The fixed "we've moved" reply must be sent FROM the old number with
        # whatever credential owns it — Option B wiring, Step 10.
        logger.info(
            "WhatsApp message for bot %s arrived on a previous number — no reply until Step 10",
            tenant.tenant_id,
        )
        return

    item = _item_for(message, tenant)
    if item is None:
        return

    key = (tenant.tenant_id, message.customer_key)
    conversation = _conversations.get(key)
    if conversation is None:
        conversation = _conversations[key] = _Conversation(
            tenant.tenant_id, message.customer_key, message.reply_address, message.wa_id
        )
    elif message.wa_id and not conversation.phone:
        # Meta started sharing the number mid-conversation: prefer it.
        conversation.phone, conversation.address = message.wa_id, message.wa_id

    if not _within_caps(tenant, conversation):
        return
    conversation.pending.append(item)
    if not conversation.running:
        conversation.running = True
        _spawn(_drain(conversation))


def _item_for(message: InboundMessage, tenant: TenantConfig) -> _Item | None:
    age = time.time() - message.timestamp if message.timestamp else 0.0
    if age > MAX_MESSAGE_AGE_SECONDS:
        logger.info(
            "WhatsApp message %s for bot %s is %.0fh old — outside the reply window, dropped",
            message.message_id,
            tenant.tenant_id,
            age / 3600,
        )
        return None
    stale = age > tenant.whatsapp.stale_after_minutes * 60

    if message.kind == "reply":
        text, postback = decode_reply_id(message.reply_id, message.text)
        if not text:
            return None
        return _Item(message.message_id, text, postback=postback, stale=stale, discrete=True)
    if message.type == "audio":
        # Step 11 transcribes; until then, say so rather than fall silent.
        return _Item(message.message_id, VOICE_NOTE_REPLY, fixed=True)
    text = message.as_turn_text()
    if text:
        return _Item(message.message_id, text, stale=stale)
    if message.kind == "unsupported":
        return _Item(message.message_id, UNSUPPORTED_REPLY, fixed=True)
    return None  # a reaction or a sticker: nothing anybody wants answered


def _within_caps(tenant: TenantConfig, conversation: _Conversation) -> bool:
    """D10's spend caps. Per customer: one fixed notice per window, then
    silence. Per bot: silence, logged once a day. Always on — they are each
    bot's own config, not the global HTTP rate limiter's switch."""
    settings = tenant.whatsapp
    if (
        _hit(
            "wa-user",
            f"{tenant.tenant_id}:{conversation.key}",
            limit=settings.max_turns_per_user_per_hour,
            window_seconds=3600,
        )
        is not None
    ):
        now = time.monotonic()
        if now >= conversation.rate_noticed_until:
            conversation.rate_noticed_until = now + 3600
            conversation.pending.append(
                _Item("rate-notice", RATE_NOTICE, fixed=True, discrete=True)
            )
            if not conversation.running:
                conversation.running = True
                _spawn(_drain(conversation))
        return False
    if (
        _hit("wa-tenant", tenant.tenant_id, limit=settings.max_turns_per_day, window_seconds=86400)
        is not None
    ):
        now = time.monotonic()
        if now - _daily_cap_logged.get(tenant.tenant_id, -1e9) > 86400:
            _daily_cap_logged[tenant.tenant_id] = now
            logger.error(
                "WhatsApp: bot %s hit its daily cap of %d turns — further messages are "
                "not answered until the window resets",
                tenant.tenant_id,
                settings.max_turns_per_day,
            )
        return False
    return True


def _spawn(coro) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def _persist(conversation: _Conversation, write) -> None:
    """Queue a transcript write behind this conversation's previous one.

    Off the turn's critical path: each write is a round trip to Supabase
    (us-east-1), and three of them used to sit in front of, or behind, every
    reply. Queued per conversation rather than fired independently because
    order matters — `chat_messages.session_id` references the session row,
    so the session insert must land before the first message.
    """
    previous = conversation.writes

    async def _after_previous() -> None:
        if previous is not None:
            await asyncio.gather(previous, return_exceptions=True)
        await write()

    conversation.writes = _spawn(_after_previous())


async def _drain(conversation: _Conversation) -> None:
    try:
        while conversation.pending:
            batch = _take_batch(conversation.pending)
            try:
                await _run(conversation, batch)
            except Exception:  # noqa: BLE001 — one bad turn never stalls the queue
                logger.exception("WhatsApp turn failed for bot %s", conversation.tenant_id)
    finally:
        conversation.running = False


def _take_batch(pending: list[_Item]) -> list[_Item]:
    """The next turn's input: one fixed reply or tap alone, else every
    consecutive typed message (the coalescing)."""
    first = pending.pop(0)
    if first.fixed or first.discrete:
        return [first]
    batch = [first]
    while pending and not pending[0].fixed and not pending[0].discrete:
        batch.append(pending.pop(0))
    return batch


async def _run(conversation: _Conversation, batch: list[_Item]) -> None:
    try:
        tenant = get_tenant_config(conversation.tenant_id)
    except TenantNotFoundError:
        logger.warning("WhatsApp: bot %s vanished mid-conversation", conversation.tenant_id)
        return
    to = conversation.address

    last_real = next(
        (i.message_id for i in reversed(batch) if i.message_id.startswith("wamid")), None
    )
    if last_real:
        # Concurrently with the turn, not before it: it's a round trip to
        # Meta that the reply never needed to wait for.
        _spawn(_quietly(api.mark_read_typing(tenant, last_real), "read receipt"))

    if batch[0].fixed:
        await _send_all(tenant, [text_message(to, batch[0].text)])
        return

    session_id = _session(conversation, tenant)
    text = "\n".join(item.text for item in batch)
    _persist(conversation, lambda: _record(tenant.tenant_id, session_id, "user", text))

    brain_started = time.monotonic()
    turn, stats = await _brain_turn(tenant, conversation, session_id, text, batch[0].postback)
    brain_ms = (time.monotonic() - brain_started) * 1000
    messages = render_turn(turn, tenant, to=to, stale=any(item.stale for item in batch))
    send_started = time.monotonic()
    await _send_all(tenant, messages)
    send_ms = (time.monotonic() - send_started) * 1000
    reply = APOLOGY if turn.failed else turn.text
    _persist(conversation, lambda: _record(tenant.tenant_id, session_id, "assistant", reply))

    # One line per turn, so "it felt slow" is a number, not a guess. No
    # content and no customer identifiers — only shape and timings.
    logger.info(
        "WhatsApp turn bot=%s in=%d brain=%.0fms (first_token=%sms llm_requests=%s) "
        "send=%.0fms out=%d total=%.0fms%s",
        tenant.tenant_id,
        len(batch),
        brain_ms,
        stats.get("first_token_ms", "-"),
        stats.get("llm_requests", "-"),
        send_ms,
        len(messages),
        (time.monotonic() - batch[0].received_at) * 1000,
        " FAILED" if turn.failed else "",
    )


async def _brain_turn(
    tenant: TenantConfig,
    conversation: _Conversation,
    session_id: str,
    text: str,
    postback: str | None,
) -> tuple[TurnOutput, dict]:
    turn = TurnOutput()
    tokens: list[str] = []
    stats: dict = {}
    started = time.monotonic()
    try:
        async with asyncio.timeout(TURN_TIMEOUT_SECONDS):
            async for event in stream_turn(
                text=text,
                tenant_id=tenant.tenant_id,
                session_id=f"wa:{session_id}",
                channel="chat",
                surface="whatsapp",
                # No number for a username adopter: the model then asks for
                # one if a booking needs it, instead of being told a BSUID.
                caller_number=f"+{conversation.phone}" if conversation.phone else None,
                postback=postback,
            ):
                if event.type == "token":
                    if not tokens:
                        stats["first_token_ms"] = round((time.monotonic() - started) * 1000)
                    tokens.append(event.text)
                elif event.type == "actions":
                    turn.actions.extend(event.data.get("actions") or [])
                elif event.type == "cards":
                    turn.cards = list(event.data.get("cards") or [])
                elif event.type == "suggestions":
                    turn.slots = list(event.data.get("slots") or [])
                elif event.type == "handoff":
                    turn.handoff = dict(event.data)
                elif event.type == "error":
                    turn.failed = True
                elif event.type == "final":
                    stats["llm_requests"] = event.data.get("llm_requests")
                # acknowledgement / tool_start / tool_result / final: not sent.
    except TimeoutError:
        logger.warning(
            "WhatsApp turn for bot %s timed out after %.0fs", tenant.tenant_id, TURN_TIMEOUT_SECONDS
        )
        turn.failed = True
    except Exception:  # noqa: BLE001 — the customer still gets an answer
        logger.exception("WhatsApp turn crashed for bot %s", tenant.tenant_id)
        turn.failed = True
    turn.text = "".join(tokens)
    return turn, stats


async def _send_all(tenant: TenantConfig, messages: list[dict]) -> None:
    """Send in order, awaiting each response (D3); retry a transient failure
    once; stop at the first permanent one rather than send half a reply."""
    for payload in messages:
        for attempt in (1, 2):
            try:
                await api.send(tenant, payload)
                break
            except WhatsAppSendError as exc:
                if exc.retryable and attempt == 1:
                    await asyncio.sleep(
                        _PAIR_RATE_RETRY_SECONDS if exc.code == 131056 else _RETRY_SECONDS
                    )
                    continue
                logger.warning(
                    "WhatsApp send failed for bot %s: code=%s category=%s (%s)",
                    tenant.tenant_id,
                    exc.code,
                    exc.category,
                    exc,
                )
                return
            except (WhatsAppNotConnectedError, TenantSecretError) as exc:
                logger.error(
                    "WhatsApp send impossible for bot %s: %s: %s",
                    tenant.tenant_id,
                    type(exc).__name__,
                    exc,
                )
                return


async def _quietly(awaitable, what: str) -> None:
    try:
        await awaitable
    except Exception as exc:  # noqa: BLE001 — a missing tick never costs the reply
        logger.info("WhatsApp %s failed (%s: %s)", what, type(exc).__name__, exc)


def _session(conversation: _Conversation, tenant: TenantConfig) -> str:
    """This burst of conversation's session id; a new one after
    `session_idle_hours` of silence (D7). The id is ours, so it's known at
    once; the row is written in the background, first in the write queue."""
    now = time.time()
    idle_limit = tenant.whatsapp.session_idle_hours * 3600
    if conversation.session_id is None or now - conversation.last_activity > idle_limit:
        session_id = conversation.session_id = f"wa_{uuid.uuid4().hex}"
        tenant_id = tenant.tenant_id

        async def _start() -> None:
            try:
                await get_store().astart_chat_session(
                    # `origin` marks the surface until 0013 adds a real column (Step 7).
                    ChatSession(id=session_id, tenant_id=tenant_id, origin="whatsapp")
                )
            except Exception:  # noqa: BLE001 — transcripts are best-effort
                logger.exception("WhatsApp: could not record a chat session for bot %s", tenant_id)

        _persist(conversation, _start)
    conversation.last_activity = now
    return conversation.session_id


async def _record(tenant_id: str, session_id: str, role: str, content: str) -> None:
    if not content:
        return
    try:
        await get_store().arecord_chat_message(
            ChatMessage(tenant_id=tenant_id, session_id=session_id, role=role, content=content)
        )
    except Exception:  # noqa: BLE001 — a failed write never breaks a conversation
        logger.exception("WhatsApp: could not record a %s message for bot %s", role, tenant_id)


async def drain(timeout: float) -> None:
    """Shutdown: let in-flight turns send their replies (bounded)."""
    if not _tasks:
        return
    pending = set(_tasks)
    logger.info("waiting up to %.0fs for %d WhatsApp turn(s) to finish", timeout, len(pending))
    _done, still_running = await asyncio.wait(pending, timeout=timeout)
    if still_running:
        logger.warning(
            "%d WhatsApp turn(s) still running at shutdown — their replies are lost",
            len(still_running),
        )
        for task in still_running:
            task.cancel()


async def wait_idle() -> None:
    """Test hook: until every queued turn has finished."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def reset_whatsapp_runner() -> None:
    """Test hook — module state is process-global."""
    _conversations.clear()
    _daily_cap_logged.clear()
    for task in list(_tasks):
        task.cancel()
    _tasks.clear()
