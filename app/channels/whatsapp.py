"""`/whatsapp/webhook` — Meta's WhatsApp Cloud API webhook (Phase 9.5, Step 3).

One URL for the whole app, every bot: each inbound message names the number
it was sent to (`metadata.phone_number_id`), and `resolve_whatsapp_number`
maps that to the bot that owns it.

The route's whole job is to get Meta a 200 fast without trusting anything it
hasn't verified (plans/phase9.5-whatsapp-deployment.md, D2 and Step 3):

1. read the raw body, capped at Meta's stated 3 MB;
2. verify `X-Hub-Signature-256` — HMAC-SHA256 of the raw body under the app
   secret — BEFORE parsing a byte of it;
3. parse, de-duplicate, route; hand each message to the runner, which
   returns immediately (`whatsapp_turns.accept`);
4. answer 200 for every correctly signed request, whatever happened inside.

Why 200 even for an unknown or disabled bot's number: anything else makes
Meta retry "with decreasing frequency… for up to 7 days", which buys a week
of redeliveries for a number nobody answers. Why NOT 200 for a bad
signature: that request didn't come from Meta, and a 401 tells it nothing.

Both routes 404 while `WHATSAPP_ENABLED=false`, like the admin surface.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse, Response

from app.channels import whatsapp_turns
from app.channels.whatsapp_schema import (
    MAX_WEBHOOK_BYTES,
    AccountEvent,
    EchoMessage,
    InboundMessage,
    OtherChange,
    StatusUpdate,
    parse_webhook,
)
from app.config import get_settings
from app.tenancy.loader import resolve_whatsapp_number
from app.tenancy.repository import TenantNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(tags=["whatsapp"])

WEBHOOK_PATH = "/whatsapp/webhook"


def _require_enabled() -> None:
    if not get_settings().whatsapp_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


# --- GET: Meta's verification handshake ---------------------------------------


@router.get(WEBHOOK_PATH, include_in_schema=False)
async def verify_webhook(
    mode: str | None = Query(default=None, alias="hub.mode"),
    token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> PlainTextResponse:
    """Echo `hub.challenge` iff `hub.verify_token` is ours.

    Meta sends this when an operator presses "Verify and save" in the App
    Dashboard. The challenge goes back as plain text — a JSON-quoted string
    fails verification. An unset verify token refuses everything: there is
    no "open" mode for a check whose only purpose is to be a check.
    """
    _require_enabled()
    expected = get_settings().whatsapp_verify_token
    if (
        mode == "subscribe"
        and expected
        and token is not None
        and hmac.compare_digest(token.encode(), expected.encode())
        and challenge is not None
    ):
        return PlainTextResponse(challenge)
    logger.warning("WhatsApp webhook verification refused (mode=%s)", mode)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)


# --- POST: deliveries -----------------------------------------------------------


@router.post(WEBHOOK_PATH, include_in_schema=False)
async def receive_webhook(request: Request) -> Response:
    _require_enabled()
    settings = get_settings()
    if not settings.whatsapp_app_secret:
        # Production preflight refuses to boot like this. Anywhere else,
        # refuse rather than accept unsigned traffic: a forged message would
        # spend real money and could book a real job.
        logger.error("WhatsApp webhook refused: WHATSAPP_APP_SECRET is unset")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE)
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE)

    if not signature_is_valid(body, request.headers.get("x-hub-signature-256"), settings):
        logger.warning("WhatsApp webhook refused: bad or missing X-Hub-Signature-256")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)

    try:
        payload = json.loads(body)
    except ValueError:
        # Signed by Meta but not JSON: nothing to do, and nothing to retry.
        logger.warning("WhatsApp webhook: signed body was not JSON (%d bytes)", len(body))
        return Response(status_code=status.HTTP_200_OK)

    if settings.whatsapp_capture_dir is not None:
        _capture(payload, settings.whatsapp_capture_dir)

    for event in parse_webhook(payload):
        try:
            _dispatch(event)
        except Exception:  # noqa: BLE001 — one event never costs Meta its 200
            logger.exception("WhatsApp webhook: failed handling %s", type(event).__name__)
    return Response(status_code=status.HTTP_200_OK)


def signature_is_valid(body: bytes, header: str | None, settings=None) -> bool:
    """`X-Hub-Signature-256: sha256=<hex>` == HMAC-SHA256(app secret, body).

    Computed over the RAW bytes: re-serialising parsed JSON would change
    whitespace or key order and never match.
    """
    secret = (settings or get_settings()).whatsapp_app_secret
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()
    provided = header.removeprefix("sha256=").strip().lower().encode("utf-8", "replace")
    # Bytes, not str: compare_digest raises TypeError on non-ASCII str, which
    # would turn a forged header into a 500 instead of a 401.
    return hmac.compare_digest(expected, provided)


def _dispatch(event) -> None:
    if isinstance(event, InboundMessage):
        _handle_inbound(event)
    elif isinstance(event, StatusUpdate):
        _handle_status(event)
    elif isinstance(event, AccountEvent):
        # Step 10 acts on PARTNER_REMOVED (disable the bot, alert the
        # operator). Until then it must at least be loud.
        logger.warning(
            "WhatsApp account_update event=%s reason=%s initiated_by=%s account=%s",
            event.event,
            event.reason,
            event.initiated_by,
            event.messaging_account_id,
        )
    elif isinstance(event, EchoMessage):
        logger.info("WhatsApp staff echo received (coexistence human pause is Step 10)")
    elif isinstance(event, OtherChange):
        logger.debug("WhatsApp webhook field %s ignored", event.field)


def _handle_inbound(message: InboundMessage) -> None:
    if not _seen.first_time(message.message_id):
        logger.info("WhatsApp duplicate delivery %s ignored", message.message_id)
        return
    try:
        route = resolve_whatsapp_number(message.phone_number_id)
    except TenantNotFoundError as exc:
        # Unknown, ambiguous, archived or WhatsApp-off (ChannelDisabledError
        # and TenantArchivedError both subclass this). 200 and silence; the
        # resolver already logged the specific reason.
        _refusals.note(message.phone_number_id, type(exc).__name__)
        return
    whatsapp_turns.accept(route, message)


def _handle_status(update: StatusUpdate) -> None:
    if update.status == "failed":
        for error in update.errors or ():
            logger.warning(
                "WhatsApp send %s failed: code=%s category=%s %s",
                update.message_id,
                error.code,
                error.category,
                error.title,
            )
        if not update.errors:
            logger.warning("WhatsApp send %s failed with no error detail", update.message_id)
    else:
        logger.debug("WhatsApp send %s %s", update.message_id, update.status)


def _capture(payload: object, directory) -> None:
    """Dev-only raw capture (WHATSAPP_CAPTURE_DIR). Never raises."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        (directory / f"{stamp}.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("WhatsApp capture failed (%s: %s)", type(exc).__name__, exc)


# --- process-local de-duplication (D2) ----------------------------------------


class _SeenMessages:
    """Message ids delivered recently, so a Meta retry of a message we have
    already accepted is dropped instead of answered twice.

    Process-local, like every other cache in this single-replica app. It
    covers Meta's fast retries; a retry landing after a redeploy is caught
    by the `chat_messages` unique index instead (Step 7).
    """

    def __init__(self, *, ttl_seconds: float = 3600.0, max_entries: int = 50_000) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def first_time(self, message_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._seen and (
                len(self._seen) >= self._max or next(iter(self._seen.values())) < now - self._ttl
            ):
                self._seen.popitem(last=False)
            if message_id in self._seen:
                return False
            self._seen[message_id] = now
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


class _Refusals:
    """Logs each refused (number, reason) once per process, not once per
    message — an unrouted number's every message would otherwise spam."""

    def __init__(self) -> None:
        self._noted: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def note(self, phone_number_id: str, reason: str) -> None:
        with self._lock:
            if (phone_number_id, reason) in self._noted:
                return
            self._noted.add((phone_number_id, reason))
        logger.warning(
            "WhatsApp messages to number %s are not answered (%s)", phone_number_id, reason
        )

    def reset(self) -> None:
        with self._lock:
            self._noted.clear()


_seen = _SeenMessages()
_refusals = _Refusals()


def reset_whatsapp_webhook_state() -> None:
    """Test hook — module state is process-global."""
    _seen.reset()
    _refusals.reset()
