"""Meta WhatsApp Cloud API wire format — the only place it lives (Phase 9.5, D8).

What `vapi_schema.py` is to Vapi: inbound webhook parsing, outbound message
builders, every Meta field limit as a named constant, error-code
classification, log redaction, and the one function that builds a Graph URL.
If Meta changes a payload, this file is the edit.

The Graph URL builder matters on a known schedule. Meta's new account model
(rollout from 23 Sep 2026) replaces the phone-number id in API paths with a
WhatsApp-account (WAAC) id from its "Phase 3" (H1 2028), and requires
`messaging_account_id` from "Phase 2" (H1 2027) when a token reaches several
Messaging accounts on one number. Every path is built by `graph_url`, so
both cutovers are an edit here, not a hunt through the adapter.

Shapes and limits were read from Meta's reference docs on 2026-10-03. Where
the docs left a value unstated it is marked ⚠️ VERIFY and must be confirmed
against a live payload (plans/phase9.5-whatsapp-deployment.md, Step 0).

Builders VALIDATE, they never truncate: shaping a turn to fit Meta's limits
is the renderer's job (Step 5), and a builder that silently cut text would
hide a renderer bug. A builder raising `WhatsAppPayloadError` is a bug in its
caller; Meta refusing the payload instead would cost a round trip and a
customer-visible failure.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.config import get_settings

logger = logging.getLogger(__name__)

# --- limits (Meta reference docs, read 2026-10-03) ---------------------------

#: A plain text message body.
TEXT_BODY_MAX = 4096
#: Reply-button message body; also the media-carousel main body.
INTERACTIVE_BODY_MAX = 1024
#: ⚠️ VERIFY — Meta's CTA URL page states no body limit; assumed to match
#: the other interactive types until a live send says otherwise.
CTA_URL_BODY_MAX = 1024
#: A list message body (lists carry long text; reply buttons cannot).
LIST_BODY_MAX = 4096
HEADER_TEXT_MAX = 60
FOOTER_TEXT_MAX = 60
#: Reply-button label, list open-button label, CTA label, carousel buttons.
BUTTON_TITLE_MAX = 20
BUTTON_ID_MAX = 256
REPLY_BUTTONS_MAX = 3
LIST_ROWS_MAX = 10
LIST_SECTIONS_MAX = 10
LIST_ROW_ID_MAX = 200
LIST_ROW_TITLE_MAX = 24
LIST_ROW_DESCRIPTION_MAX = 72
LIST_SECTION_TITLE_MAX = 24
CAROUSEL_CARDS_MIN = 2
CAROUSEL_CARDS_MAX = 10
CAROUSEL_CARD_BODY_MAX = 160
CAROUSEL_CARD_BODY_MAX_LINE_BREAKS = 2
#: ⚠️ VERIFY — Meta documents "one or more" quick replies per card and shows
#: two; no maximum is stated. Two is the documented-safe ceiling.
CAROUSEL_QUICK_REPLIES_MAX = 2
#: Meta: "Webhook payloads can be up to 3 MB."
MAX_WEBHOOK_BYTES = 3 * 1024 * 1024

_DIGITS = re.compile(r"^\d{1,32}$")
#: Meta: an ISO 3166 alpha-2 country code, a period, then up to 128
#: alphanumerics — e.g. "US.13491208655302741918".
_BSUID = re.compile(r"^[A-Z]{2}\.[A-Za-z0-9]{1,128}$")
_ELLIPSIS = "…"


class WhatsAppPayloadError(ValueError):
    """An outbound payload would break one of Meta's documented limits."""


# --- Graph URLs --------------------------------------------------------------


def graph_url(target_id: str, edge: str | None = None) -> str:
    """The absolute Graph API URL for `target_id` (a phone-number, media or
    Messaging-account id) and an optional `edge` (`messages`, `register`...).

    Absolute, not relative to a client `base_url`: one shared client serves
    every bot, and a test's injected client works unchanged. The id is
    checked to be digits so a config value can never inject a path.
    """
    if not _DIGITS.match(target_id):
        raise WhatsAppPayloadError(f"Graph target id must be digits, got {target_id!r}")
    settings = get_settings()
    url = f"{settings.whatsapp_graph_api_base}/{settings.whatsapp_graph_version}/{target_id}"
    return f"{url}/{edge}" if edge else url


# --- inbound: webhook parsing ------------------------------------------------

InboundKind = Literal["text", "reply", "media", "location", "reaction", "unsupported"]

_MEDIA_TYPES = ("image", "video", "document", "audio", "sticker")
_MEDIA_NOUN = {"image": "a photo", "video": "a video", "document": "a document"}


@dataclass(frozen=True)
class Location:
    latitude: float | None
    longitude: float | None
    name: str | None = None
    address: str | None = None


@dataclass(frozen=True)
class InboundMessage:
    """One message a customer sent to one of our numbers.

    WHO sent it is two fields, and only one is guaranteed. Since April 2026
    every message carries the customer's business-scoped user id (BSUID,
    `from_user_id` → `user_id`); the phone number (`from` → `wa_id`) is
    omitted for a customer who has adopted a WhatsApp username, unless this
    number exchanged messages with them in the last 30 days or they're in
    the contact book (Meta, business-scoped-user-ids). So `customer_key` —
    the BSUID when present — is the durable identity, and `reply_address`
    prefers the phone number (Meta: `to` takes precedence over `recipient`).
    """

    phone_number_id: str
    #: The customer's phone number, digits only. None for a username adopter.
    wa_id: str | None
    message_id: str
    timestamp: int
    #: Meta's own message type (`text`, `interactive`, `button`, `image`...).
    type: str
    kind: InboundKind
    profile_name: str | None = None
    #: Text body, media caption, or the tapped button's title.
    text: str | None = None
    #: A tapped reply button / list row id, or a template quick-reply payload.
    reply_id: str | None = None
    media_id: str | None = None
    #: Meta now includes a download URL inline; it still needs our bearer.
    media_url: str | None = None
    media_mime_type: str | None = None
    #: An audio message recorded as a voice note (vs. a forwarded file).
    voice: bool = False
    location: Location | None = None
    #: For a reaction: the message reacted to, and the emoji ("" = removed).
    reacted_to: str | None = None
    emoji: str | None = None
    #: The earlier message this one replies to (a quoted reply or button tap).
    context_id: str | None = None
    #: The business-scoped user id, e.g. "PK.13491208655302741918". Scoped to
    #: our business portfolio; regenerated if the customer changes number.
    user_id: str | None = None

    @property
    def customer_key(self) -> str:
        """Who this is, durably: the BSUID, else the phone number."""
        return self.user_id or self.wa_id or ""

    @property
    def reply_address(self) -> str:
        """Where a reply goes: the phone number when Meta shared it, else the BSUID."""
        return self.wa_id or self.user_id or ""

    def as_turn_text(self) -> str | None:
        """What the brain reads for this message, or None for "nothing to answer".

        None covers reactions, stickers, unsupported types and audio: a voice
        note needs transcription (Step 11) or a fixed "please type" reply,
        both of which are the adapter's decision, not a guess made here.
        """
        if self.kind in ("text", "reply"):
            return self.text or None
        if self.kind == "location" and self.location is not None:
            loc = self.location
            place = ", ".join(p for p in (loc.name, loc.address) if p)
            coords = (
                f" ({loc.latitude}, {loc.longitude})"
                if loc.latitude is not None and loc.longitude is not None
                else ""
            )
            return f"Shared a location: {place or 'pinned point'}{coords}"
        if self.kind == "media" and self.type in _MEDIA_NOUN:
            note = f"(sent {_MEDIA_NOUN[self.type]})"
            return f"{self.text} {note}" if self.text else note
        return None


@dataclass(frozen=True)
class MetaError:
    code: int | None
    title: str = ""
    message: str = ""
    details: str = ""

    @property
    def category(self) -> ErrorCategory:
        return classify_error(self.code)


@dataclass(frozen=True)
class StatusUpdate:
    """Meta's report on a message WE sent: sent / delivered / read / failed."""

    phone_number_id: str
    message_id: str
    recipient_id: str
    status: str
    timestamp: int
    errors: tuple[MetaError, ...] = ()
    billable: bool | None = None
    pricing_category: str | None = None
    pricing_type: str | None = None


@dataclass(frozen=True)
class AccountEvent:
    """`account_update` — e.g. a client disconnecting us (`PARTNER_REMOVED`)."""

    messaging_account_id: str
    event: str
    phone_number: str | None = None
    reason: str | None = None
    initiated_by: str | None = None


@dataclass(frozen=True)
class EchoMessage:
    """`smb_message_echoes` (Option B coexistence): staff replied to a
    customer from the WhatsApp Business app. ⚠️ VERIFY the field layout
    against a live payload before Step 10 relies on it."""

    phone_number_id: str | None
    to: str
    message_id: str
    timestamp: int
    text: str | None = None


@dataclass(frozen=True)
class OtherChange:
    """A webhook field this adapter doesn't act on (`history`,
    `smb_app_state_sync`...). Surfaced so the route can count it."""

    field: str
    messaging_account_id: str | None = None


WebhookEvent = InboundMessage | StatusUpdate | AccountEvent | EchoMessage | OtherChange


def parse_webhook(payload: Any) -> list[WebhookEvent]:
    """Every event in one webhook delivery, in delivery order.

    Never raises on content: one delivery can batch several entries,
    changes and messages, and a malformed item must not cost the rest of
    the batch. Anything unreadable is skipped and logged (shape only,
    never content). A payload that isn't a WhatsApp business-account
    webhook at all yields nothing.
    """
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return []
    events: list[WebhookEvent] = []
    for entry in _list(payload.get("entry")):
        account_id = _str(entry.get("id")) if isinstance(entry, dict) else None
        changes = entry.get("changes") if isinstance(entry, dict) else None
        for change in _list(changes):
            if not isinstance(change, dict):
                continue
            field = _str(change.get("field")) or ""
            value = change.get("value") if isinstance(change.get("value"), dict) else {}
            try:
                events.extend(_parse_change(field, value, account_id))
            except Exception:  # noqa: BLE001 — one bad change never sinks the batch
                logger.warning(
                    "skipping unreadable WhatsApp webhook change field=%s keys=%s",
                    field,
                    sorted(value),
                    exc_info=True,
                )
    return events


def _parse_change(field: str, value: dict, account_id: str | None) -> list[WebhookEvent]:
    if field == "messages":
        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
        phone_number_id = _str(metadata.get("phone_number_id"))
        if not phone_number_id:
            logger.warning("WhatsApp messages change with no metadata.phone_number_id — skipped")
            return []
        names: dict[str | None, str | None] = {}
        for contact in _list(value.get("contacts")):
            if isinstance(contact, dict):
                name = _str((contact.get("profile") or {}).get("name"))
                for key in (_str(contact.get("wa_id")), _str(contact.get("user_id"))):
                    if key:
                        names[key] = name
        parsed: list[WebhookEvent] = []
        for raw in _list(value.get("messages")):
            message = _parse_message(raw, phone_number_id, names)
            if message is not None:
                parsed.append(message)
        for raw in _list(value.get("statuses")):
            status = _parse_status(raw, phone_number_id)
            if status is not None:
                parsed.append(status)
        return parsed

    if field == "account_update":
        info = value.get("disconnection_info") if isinstance(value, dict) else None
        info = info if isinstance(info, dict) else {}
        return [
            AccountEvent(
                messaging_account_id=account_id or "",
                event=_str(value.get("event")) or "",
                phone_number=_str(value.get("phone_number")),
                reason=_str(info.get("reason")),
                initiated_by=_str(info.get("initiated_by")),
            )
        ]

    if field == "smb_message_echoes":
        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
        echoes: list[WebhookEvent] = []
        for raw in _list(value.get("message_echoes")):
            if not isinstance(raw, dict) or not _str(raw.get("to")) or not _str(raw.get("id")):
                continue
            echoes.append(
                EchoMessage(
                    phone_number_id=_str(metadata.get("phone_number_id")),
                    to=_str(raw["to"]) or "",
                    message_id=_str(raw["id"]) or "",
                    timestamp=_int(raw.get("timestamp")),
                    text=_str((raw.get("text") or {}).get("body")),
                )
            )
        return echoes

    return [OtherChange(field=field, messaging_account_id=account_id)]


def _parse_message(
    raw: Any, phone_number_id: str, names: dict[str | None, str | None]
) -> InboundMessage | None:
    if not isinstance(raw, dict):
        return None
    wa_id, message_id, mtype = _str(raw.get("from")), _str(raw.get("id")), _str(raw.get("type"))
    user_id = _str(raw.get("from_user_id"))
    if not (wa_id or user_id) or not message_id or not mtype:
        # Requiring `from` alone would silently drop every customer who has
        # adopted a WhatsApp username: Meta omits their number, keeps the BSUID.
        logger.warning("WhatsApp message missing sender/id/type — skipped (type=%s)", mtype)
        return None
    context = raw.get("context") if isinstance(raw.get("context"), dict) else {}
    base = dict(
        phone_number_id=phone_number_id,
        wa_id=wa_id,
        user_id=user_id,
        message_id=message_id,
        timestamp=_int(raw.get("timestamp")),
        type=mtype,
        profile_name=names.get(wa_id) or names.get(user_id),
        context_id=_str(context.get("id")),
    )
    body = raw.get(mtype) if isinstance(raw.get(mtype), dict) else {}

    if mtype == "text":
        return InboundMessage(**base, kind="text", text=_str(body.get("body")))

    if mtype == "interactive":
        itype = _str(body.get("type"))
        reply = body.get(itype) if itype in ("button_reply", "list_reply") else None
        if isinstance(reply, dict) and _str(reply.get("id")):
            return InboundMessage(
                **base, kind="reply", reply_id=_str(reply["id"]), text=_str(reply.get("title"))
            )
        return InboundMessage(**base, kind="unsupported")

    if mtype == "button":  # a quick-reply button on a template message
        return InboundMessage(
            **base,
            kind="reply",
            reply_id=_str(body.get("payload")),
            text=_str(body.get("text")) or _str(body.get("payload")),
        )

    if mtype in _MEDIA_TYPES:
        return InboundMessage(
            **base,
            kind="media",
            text=_str(body.get("caption")),
            media_id=_str(body.get("id")),
            media_url=_str(body.get("url")),
            media_mime_type=_str(body.get("mime_type")),
            voice=bool(body.get("voice")) if mtype == "audio" else False,
        )

    if mtype == "location":
        return InboundMessage(
            **base,
            kind="location",
            location=Location(
                latitude=_float(body.get("latitude")),
                longitude=_float(body.get("longitude")),
                name=_str(body.get("name")),
                address=_str(body.get("address")),
            ),
        )

    if mtype == "reaction":
        return InboundMessage(
            **base,
            kind="reaction",
            reacted_to=_str(body.get("message_id")),
            emoji=_str(body.get("emoji")) or "",
        )

    return InboundMessage(**base, kind="unsupported")


def _parse_status(raw: Any, phone_number_id: str) -> StatusUpdate | None:
    if not isinstance(raw, dict) or not _str(raw.get("id")) or not _str(raw.get("status")):
        return None
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    billable = pricing.get("billable")
    return StatusUpdate(
        phone_number_id=phone_number_id,
        message_id=_str(raw["id"]) or "",
        recipient_id=_str(raw.get("recipient_id")) or "",
        status=_str(raw["status"]) or "",
        timestamp=_int(raw.get("timestamp")),
        errors=tuple(_parse_error_item(e) for e in _list(raw.get("errors")) if isinstance(e, dict)),
        billable=billable if isinstance(billable, bool) else None,
        pricing_category=_str(pricing.get("category")),
        pricing_type=_str(pricing.get("type")),
    )


def _parse_error_item(raw: dict) -> MetaError:
    data = raw.get("error_data") if isinstance(raw.get("error_data"), dict) else {}
    return MetaError(
        code=_int_or_none(raw.get("code")),
        title=_str(raw.get("title")) or "",
        message=_str(raw.get("message")) or "",
        details=_str(data.get("details")) or "",
    )


def parse_graph_error(body: Any) -> MetaError | None:
    """The `error` object of a failed Graph API response, if any."""
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return None
    err = body["error"]
    data = err.get("error_data") if isinstance(err.get("error_data"), dict) else {}
    return MetaError(
        code=_int_or_none(err.get("code")),
        title=_str(err.get("error_user_title")) or _str(err.get("type")) or "",
        message=_str(err.get("message")) or "",
        details=_str(data.get("details")) or _str(err.get("error_user_msg")) or "",
    )


# --- outbound: message builders ----------------------------------------------


@dataclass(frozen=True)
class ListRow:
    id: str
    title: str
    description: str | None = None


@dataclass(frozen=True)
class CarouselCard:
    """One card: an image (or video) header, optional body, and EITHER
    quick-reply buttons OR one URL button — never both."""

    media_url: str
    body: str | None = None
    quick_replies: tuple[tuple[str, str], ...] = ()
    url_button: tuple[str, str] | None = None
    media_type: Literal["image", "video"] = "image"


def text_message(to: str, body: str, *, preview_url: bool = False) -> dict:
    _require_text("text body", body, TEXT_BODY_MAX)
    return {
        **_envelope(to, "text"),
        "text": {"body": body, "preview_url": preview_url},
    }


def reply_buttons_message(
    to: str,
    body: str,
    buttons: Sequence[tuple[str, str]],
    *,
    header_text: str | None = None,
    header_image_url: str | None = None,
    footer: str | None = None,
) -> dict:
    """Up to 3 tappable replies under a body of at most 1024 characters."""
    _require_text("reply-button body", body, INTERACTIVE_BODY_MAX)
    if not 1 <= len(buttons) <= REPLY_BUTTONS_MAX:
        raise WhatsAppPayloadError(f"reply buttons: need 1-{REPLY_BUTTONS_MAX}, got {len(buttons)}")
    _require_buttons(buttons, "reply button")
    interactive: dict[str, Any] = {
        "type": "button",
        "body": {"text": body},
        "action": {
            "buttons": [
                {"type": "reply", "reply": {"id": bid, "title": title}} for bid, title in buttons
            ]
        },
    }
    _add_header(interactive, header_text, header_image_url)
    _add_footer(interactive, footer)
    return {**_envelope(to, "interactive"), "interactive": interactive}


def list_message(
    to: str,
    body: str,
    button_label: str,
    rows: Sequence[ListRow],
    *,
    section_title: str | None = None,
    header_text: str | None = None,
    footer: str | None = None,
) -> dict:
    """A tap-to-open pick-list of up to 10 rows, in one section."""
    _require_text("list body", body, LIST_BODY_MAX)
    _require_text("list button label", button_label, BUTTON_TITLE_MAX)
    if not 1 <= len(rows) <= LIST_ROWS_MAX:
        raise WhatsAppPayloadError(f"list rows: need 1-{LIST_ROWS_MAX}, got {len(rows)}")
    ids = [row.id for row in rows]
    if len(set(ids)) != len(ids):
        raise WhatsAppPayloadError("list row ids must be unique")
    section: dict[str, Any] = {"rows": []}
    if section_title is not None:
        _require_text("list section title", section_title, LIST_SECTION_TITLE_MAX)
        section["title"] = section_title
    for row in rows:
        _require_text("list row id", row.id, LIST_ROW_ID_MAX)
        _require_text("list row title", row.title, LIST_ROW_TITLE_MAX)
        item = {"id": row.id, "title": row.title}
        if row.description:
            _require_text("list row description", row.description, LIST_ROW_DESCRIPTION_MAX)
            item["description"] = row.description
        section["rows"].append(item)
    interactive: dict[str, Any] = {
        "type": "list",
        "body": {"text": body},
        "action": {"button": button_label, "sections": [section]},
    }
    _add_header(interactive, header_text, None)
    _add_footer(interactive, footer)
    return {**_envelope(to, "interactive"), "interactive": interactive}


def cta_url_message(
    to: str,
    body: str,
    display_text: str,
    url: str,
    *,
    header_image_url: str | None = None,
    footer: str | None = None,
) -> dict:
    """One button that opens `url` — so a raw link never sits in the text."""
    _require_text("CTA body", body, CTA_URL_BODY_MAX)
    _require_text("CTA label", display_text, BUTTON_TITLE_MAX)
    _require_web_url("CTA url", url)
    interactive: dict[str, Any] = {
        "type": "cta_url",
        "body": {"text": body},
        "action": {"name": "cta_url", "parameters": {"display_text": display_text, "url": url}},
    }
    _add_header(interactive, None, header_image_url)
    _add_footer(interactive, footer)
    return {**_envelope(to, "interactive"), "interactive": interactive}


def carousel_message(to: str, body: str, cards: Sequence[CarouselCard]) -> dict:
    """2-10 horizontally scrolling media cards under a required body.

    Meta: "Button types and numbers must match across all cards" — every
    card has the same number of quick replies, or every card has one URL
    button. Enforced here so a mixed set fails loudly in our code, where the
    renderer can fall back to a list, instead of at Meta.
    """
    _require_text("carousel body", body, INTERACTIVE_BODY_MAX)
    if not CAROUSEL_CARDS_MIN <= len(cards) <= CAROUSEL_CARDS_MAX:
        raise WhatsAppPayloadError(
            f"carousel: need {CAROUSEL_CARDS_MIN}-{CAROUSEL_CARDS_MAX} cards, got {len(cards)}"
        )
    shapes = {("url", 1) if c.url_button else ("reply", len(c.quick_replies)) for c in cards}
    if len(shapes) != 1:
        raise WhatsAppPayloadError(
            f"carousel: every card needs the same button type and count, got {sorted(shapes)}"
        )
    built = []
    for index, card in enumerate(cards):
        _require_web_url("carousel card media", card.media_url)
        if card.url_button and card.quick_replies:
            raise WhatsAppPayloadError("carousel card: quick replies OR a URL button, not both")
        if card.url_button:
            label, url = card.url_button
            _require_text("carousel URL label", label, BUTTON_TITLE_MAX)
            _require_web_url("carousel URL", url)
            action: dict[str, Any] = {
                "name": "cta_url",
                "parameters": {"display_text": label, "url": url},
            }
        else:
            if not 1 <= len(card.quick_replies) <= CAROUSEL_QUICK_REPLIES_MAX:
                raise WhatsAppPayloadError(
                    f"carousel card: need 1-{CAROUSEL_QUICK_REPLIES_MAX} quick replies or a URL "
                    f"button, got {len(card.quick_replies)}"
                )
            _require_buttons(card.quick_replies, "carousel quick reply")
            action = {
                "buttons": [
                    {"type": "quick_reply", "quick_reply": {"id": bid, "title": title}}
                    for bid, title in card.quick_replies
                ]
            }
        # Meta's own examples use "type": "cta_url" for quick-reply cards
        # too. ⚠️ VERIFY on the first live carousel send.
        item: dict[str, Any] = {
            "card_index": index,
            "type": "cta_url",
            "header": {"type": card.media_type, card.media_type: {"link": card.media_url}},
            "action": action,
        }
        if card.body:
            _require_text("carousel card body", card.body, CAROUSEL_CARD_BODY_MAX)
            if card.body.count("\n") > CAROUSEL_CARD_BODY_MAX_LINE_BREAKS:
                raise WhatsAppPayloadError(
                    f"carousel card body allows {CAROUSEL_CARD_BODY_MAX_LINE_BREAKS} line breaks"
                )
            item["body"] = {"text": card.body}
        built.append(item)
    return {
        **_envelope(to, "interactive"),
        "interactive": {"type": "carousel", "body": {"text": body}, "action": {"cards": built}},
    }


def read_receipt(message_id: str, *, typing: bool = True) -> dict:
    """Mark a received message read and, optionally, show "typing…" — the
    WhatsApp replacement for a spoken acknowledgement (D3)."""
    payload: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }
    if typing:
        payload["typing_indicator"] = {"type": "text"}
    return payload


def truncate(text: str, limit: int) -> str:
    """`text` cut to `limit` characters, ending in an ellipsis when cut.

    For the renderer (Step 5); builders never truncate (module docstring).
    """
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + _ELLIPSIS


def _envelope(to: str, message_type: str) -> dict:
    """`to` is a phone number, or a BSUID for a customer whose number Meta
    didn't share — the latter goes in `recipient` instead (Meta: "set
    `recipient` to the user's BSUID… omit the `to` property").
    ⚠️ VERIFY on the first live send to a username adopter."""
    envelope: dict[str, Any] = {"messaging_product": "whatsapp", "recipient_type": "individual"}
    if _BSUID.match(to):
        envelope["recipient"] = to
    elif _DIGITS.match(to.lstrip("+")):
        envelope["to"] = to
    else:
        raise WhatsAppPayloadError(f"recipient must be a phone number or a BSUID, got {to!r}")
    envelope["type"] = message_type
    return envelope


def _add_header(interactive: dict, text: str | None, image_url: str | None) -> None:
    if text is not None and image_url is not None:
        raise WhatsAppPayloadError("a message has one header: text or image, not both")
    if text is not None:
        _require_text("header", text, HEADER_TEXT_MAX)
        interactive["header"] = {"type": "text", "text": text}
    elif image_url is not None:
        _require_web_url("header image", image_url)
        interactive["header"] = {"type": "image", "image": {"link": image_url}}


def _add_footer(interactive: dict, footer: str | None) -> None:
    if footer is not None:
        _require_text("footer", footer, FOOTER_TEXT_MAX)
        interactive["footer"] = {"text": footer}


def _require_text(what: str, value: str, limit: int) -> None:
    if not isinstance(value, str) or not value.strip():
        raise WhatsAppPayloadError(f"{what} is empty")
    if len(value) > limit:
        raise WhatsAppPayloadError(f"{what} is {len(value)} characters; Meta allows {limit}")


def _require_buttons(buttons: Sequence[tuple[str, str]], what: str) -> None:
    for bid, title in buttons:
        _require_text(f"{what} id", bid, BUTTON_ID_MAX)
        _require_text(f"{what} title", title, BUTTON_TITLE_MAX)
    ids = [bid for bid, _ in buttons]
    titles = [title for _, title in buttons]
    if len(set(ids)) != len(ids):
        raise WhatsAppPayloadError(f"{what} ids must be unique")
    if len(set(titles)) != len(titles):
        # Meta: "Button label text. Must be unique if using multiple buttons."
        raise WhatsAppPayloadError(f"{what} titles must be unique")


def _require_web_url(what: str, url: str) -> None:
    if not isinstance(url, str) or not re.match(r"^https?://[^\s/$.?#][^\s]*$", url):
        raise WhatsAppPayloadError(f"{what} must be an http(s) URL")


# --- errors ------------------------------------------------------------------

ErrorCategory = Literal[
    "retry",  # transient: try again later
    "window_closed",  # 24h customer service window has closed; needs a template
    "auth",  # token expired/invalid or missing permission
    "policy",  # account restricted or quality-limited
    "recipient",  # this person can't receive it
    "payload",  # our request was malformed — a bug on our side
    "registration",  # the number isn't (or can't now be) registered
    "unknown",
]

#: Meta error codes (support/error-codes, read 2026-10-03).
_ERROR_CATEGORIES: dict[int, ErrorCategory] = {
    # transient
    4: "retry",  # app-level API rate limit
    130429: "retry",  # Cloud API throughput reached
    131000: "retry",  # unknown error — "Try again"
    131016: "retry",  # service temporarily unavailable
    131056: "retry",  # too many messages to the same recipient (pair rate limit)
    131057: "retry",  # account in maintenance mode
    # the customer service window
    131047: "window_closed",  # >24h since the customer last wrote
    # credentials
    0: "auth",
    3: "auth",
    10: "auth",
    190: "auth",  # access token expired
    200: "auth",
    131005: "auth",
    # the account itself
    368: "policy",
    131031: "policy",
    131042: "policy",  # payment method problem
    131048: "policy",  # spam-rate limited
    # the recipient
    131021: "recipient",  # sender and recipient are the same number
    131026: "recipient",  # undeliverable
    131049: "recipient",  # held back for ecosystem engagement
    # our payload
    100: "payload",
    131008: "payload",
    131009: "payload",
    131051: "payload",
    131053: "payload",
    132000: "payload",
    135000: "payload",
    # registration
    131045: "registration",
    133010: "registration",
    133016: "registration",  # registration attempts exhausted (10 per 72h)
}


def classify_error(code: int | None) -> ErrorCategory:
    return _ERROR_CATEGORIES.get(code, "unknown") if code is not None else "unknown"


# --- redaction ---------------------------------------------------------------

#: Values under these keys are structural, never personal, and survive.
_KEEP_KEYS = frozenset(
    {
        "object",
        "field",
        "messaging_product",
        "recipient_type",
        "type",
        "status",
        "id",
        "phone_number_id",
        "timestamp",
        "expiration_timestamp",
        "code",
        "category",
        "pricing_model",
        "billable",
        "event",
        "reason",
        "initiated_by",
        "mime_type",
        "voice",
        "animated",
        "card_index",
    }
)
_REDACTED = "***"


def redacted(value: Any, _key: str | None = None) -> Any:
    """`value` with every customer-identifying string and coordinate replaced.

    An allowlist, not a denylist: WhatsApp payloads are customer PII end to
    end (numbers, names, message text, captions, locations), so anything not
    known to be structural is redacted — the WhatsApp cousin of the Vapi
    Twilio-credentials gotcha. The only way a payload may reach a log line.
    """
    if isinstance(value, dict):
        return {k: redacted(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redacted(v, _key) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return _REDACTED if _key in ("latitude", "longitude") else value
    return value if _key in _KEEP_KEYS else _REDACTED


# --- coercion helpers ---------------------------------------------------------


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _str(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value)
    return text if text else None


def _int(value: Any) -> int:
    parsed = _int_or_none(value)
    return parsed if parsed is not None else 0


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
