"""One brain turn → the fewest WhatsApp messages Meta's limits allow (Phase 9.5, D3).

A pure function: `render_turn(TurnOutput, tenant, to=...)` returns the
payloads, `whatsapp_api.send` sends them. Pure so every rule below is a
table-driven test, and so no network or brain is needed to check a shape.

Why the FEWEST messages: delivery order across separate sends isn't
guaranteed (Meta: "the order in which messages are delivered is not
guaranteed to match the order of your API requests"), and since 1 Oct 2026
every reply past 1,000 a month per number is billed. So the turn's text and
its buttons/cards travel together whenever a single interactive message can
hold them:

| the turn produced                    | sent as                                   |
|--------------------------------------|-------------------------------------------|
| text only                            | text (split on paragraphs past 4096)      |
| text + 1-3 reply options             | reply buttons, text as the body (≤1024)    |
| text + 4-10 options, or long text    | a list (body ≤4096, rows ≤24 + desc ≤72)  |
| text + exactly 1 link, no replies    | a CTA URL button                          |
| text + several links                 | links written into the body as lines      |
| 2-10 cards with images, uniform btns | a media carousel                          |
| 1 card                               | reply buttons / CTA with an image header  |
| cards a carousel can't hold          | a list (images dropped)                   |
| a handoff                            | the staff number appended as a line       |
| an error                             | a fixed apology — never the exception text |

Button ids are self-describing so nothing has to be remembered server-side
across a restart: `f:<flow_id>` replays a scripted flow (zero LLM requests),
`r:<text>` sends `<text>` back as if typed — exactly what the widget sends
for the same button (`widget/src/ActionButtons.tsx`). `decode_reply_id`
is the inverse, used by the runner.

Builders in `whatsapp_schema` validate and never truncate; this module is
where text is fitted to Meta's limits.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.channels.whatsapp_schema import (
    BUTTON_ID_MAX,
    BUTTON_TITLE_MAX,
    CAROUSEL_CARD_BODY_MAX,
    CAROUSEL_CARDS_MAX,
    CAROUSEL_QUICK_REPLIES_MAX,
    CTA_URL_BODY_MAX,
    INTERACTIVE_BODY_MAX,
    LIST_BODY_MAX,
    LIST_ROW_DESCRIPTION_MAX,
    LIST_ROW_ID_MAX,
    LIST_ROW_TITLE_MAX,
    LIST_ROWS_MAX,
    REPLY_BUTTONS_MAX,
    TEXT_BODY_MAX,
    CarouselCard,
    ListRow,
    carousel_message,
    cta_url_message,
    list_message,
    reply_buttons_message,
    text_message,
    truncate,
)
from app.tenancy.models import TenantConfig

logger = logging.getLogger(__name__)

#: Sent instead of the turn when it failed. Never the exception text: on the
#: widget an error frame reaches a browser the operator controls; here it
#: would reach the customer.
APOLOGY = "Sorry, something went wrong on our side. Please try again in a moment."
#: Prefixed to a reply for a message Meta delivered late (an outage replay),
#: so "are you open now?" isn't answered as if it were asked a second ago.
STALE_PREFIX = "Sorry for the slow reply. "
#: The body a carousel or list needs when the turn had no text of its own.
DEFAULT_OPTIONS_BODY = "Here are some options:"
MORE_OPTIONS_BODY = "You can also choose:"

_FLOW_PREFIX = "f:"
_REPLY_PREFIX = "r:"


@dataclass(frozen=True)
class Option:
    """A tappable choice: sends `reply` back as text, or replays a flow."""

    label: str
    reply: str
    flow_id: str | None = None


@dataclass
class TurnOutput:
    """What one brain turn produced, collected from its events."""

    text: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    slots: list[dict[str, Any]] = field(default_factory=list)
    handoff: dict[str, Any] | None = None
    failed: bool = False


def render_turn(
    turn: TurnOutput, tenant: TenantConfig, *, to: str, stale: bool = False
) -> list[dict]:
    """The WhatsApp payloads for one turn, in send order. Never empty."""
    if turn.failed:
        return [text_message(to, APOLOGY)]

    body = to_whatsapp_markdown(turn.text).strip()
    body = _with_handoff(body, turn.handoff)
    if stale and body:
        body = STALE_PREFIX + body

    links, options = _split_rows(turn.actions)
    # The model's own buttons win over check_availability's slot chips. Both
    # describe the same times in different words ("1:30pm" vs "Sunday Oct 4 at
    # 1:30pm"); merging them showed every time twice and tipped three options
    # into a six-row list (found live, 2026-10-04). Slots only fill in when the
    # model offered nothing of its own.
    options = _dedupe(options or _slot_options(turn.slots))

    messages: list[dict] = []
    if turn.cards:
        messages, leftover_body = _render_cards(to, body, turn.cards, tenant)
        body = leftover_body
        if links:
            # A carousel can't carry extra buttons; links become text lines.
            body = _append_links(body or "", links)
            links = []
        if options:
            messages += _render_options(to, body or MORE_OPTIONS_BODY, options, tenant)
        elif body:
            messages += _text_messages(to, body)
        return messages or [text_message(to, APOLOGY)]

    if options:
        if links:
            body = _append_links(body, links)
        return _render_options(to, body or DEFAULT_OPTIONS_BODY, options, tenant)

    if len(links) == 1:
        label, url = links[0]
        if body and len(body) <= CTA_URL_BODY_MAX:
            return [cta_url_message(to, body, truncate(label, BUTTON_TITLE_MAX), url)]
        if not body:
            return [cta_url_message(to, label, truncate(label, BUTTON_TITLE_MAX), url)]
        return [*_text_messages(to, body), cta_url_message(to, label, _short(label), url)]

    if links:
        body = _append_links(body, links)

    if not body:
        # The model produced nothing to say and nothing to show: still answer.
        logger.warning("WhatsApp turn for bot %s produced no content", tenant.tenant_id)
        return [text_message(to, APOLOGY)]
    return _text_messages(to, body)


def decode_reply_id(reply_id: str | None, title: str | None) -> tuple[str, str | None]:
    """A tapped button/row id → `(text, postback)`, the inverse of `_option_id`.

    `f:<flow>` → the label as text plus `flow:<flow>`, so the runner replays
    the flow with no model request. `r:<text>` → that text. Anything else
    (a template quick-reply payload, an id from a message we didn't build)
    falls back to the visible title, then the raw id.
    """
    if reply_id and reply_id.startswith(_FLOW_PREFIX) and len(reply_id) > len(_FLOW_PREFIX):
        return (title or reply_id[len(_FLOW_PREFIX) :]), f"flow:{reply_id[len(_FLOW_PREFIX) :]}"
    if reply_id and reply_id.startswith(_REPLY_PREFIX) and len(reply_id) > len(_REPLY_PREFIX):
        return reply_id[len(_REPLY_PREFIX) :], None
    return (title or reply_id or ""), None


# --- options (reply buttons / lists) -------------------------------------------


def _split_rows(rows: list[dict[str, Any]]) -> tuple[list[tuple[str, str]], list[Option]]:
    """Action rows → `(links, options)`. A `link` row opens a URL; every other
    type (`reply`, `flow`, `handoff`) is a tap that sends something back."""
    links: list[tuple[str, str]] = []
    options: list[Option] = []
    for row in rows:
        label = str(row.get("label") or "").strip()
        if not label:
            continue
        if row.get("type") == "link":
            if row.get("url"):
                links.append((label, str(row["url"])))
        elif row.get("type") == "flow" and row.get("flow"):
            options.append(Option(label=label, reply=label, flow_id=str(row["flow"])))
        else:
            options.append(Option(label=label, reply=str(row.get("value") or label)))
    return links, options


def _slot_options(slots: list[dict[str, Any]]) -> list[Option]:
    """`check_availability`'s slots, as the widget renders them: chips whose
    tap sends the slot's own label."""
    return [Option(label=str(s["label"]), reply=str(s["label"])) for s in slots if s.get("label")]


def _dedupe(options: list[Option]) -> list[Option]:
    seen: set[str] = set()
    unique: list[Option] = []
    for option in options:
        key = option.label.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(option)
    return unique


def _option_id(option: Option, limit: int) -> str:
    if option.flow_id:
        return truncate(_FLOW_PREFIX + option.flow_id, limit)
    # Cut, not ellipsised: the id is sent back verbatim as the customer's text.
    return (_REPLY_PREFIX + option.reply)[:limit]


def _render_options(to: str, body: str, options: list[Option], tenant: TenantConfig) -> list[dict]:
    if len(options) > LIST_ROWS_MAX:
        logger.warning(
            "WhatsApp: bot %s offered %d options; showing the first %d",
            tenant.tenant_id,
            len(options),
            LIST_ROWS_MAX,
        )
        options = options[:LIST_ROWS_MAX]

    titles = [_short(o.label) for o in options]
    if (
        len(options) <= REPLY_BUTTONS_MAX
        and len(set(titles)) == len(titles)  # truncation can collide
        and len(body) <= INTERACTIVE_BODY_MAX
    ):
        buttons = [(_option_id(o, BUTTON_ID_MAX), t) for o, t in zip(options, titles, strict=True)]
        return [reply_buttons_message(to, body, buttons)]

    rows = []
    for option in options:
        title = truncate(option.label, LIST_ROW_TITLE_MAX)
        description = (
            truncate(option.label, LIST_ROW_DESCRIPTION_MAX) if title != option.label else None
        )
        rows.append(
            ListRow(id=_option_id(option, LIST_ROW_ID_MAX), title=title, description=description)
        )
    ids = [r.id for r in rows]
    if len(set(ids)) != len(ids):
        # Two options whose sent-back text collides once cut: keep the first.
        unique: dict[str, ListRow] = {}
        for row in rows:
            unique.setdefault(row.id, row)
        rows = list(unique.values())

    messages: list[dict] = []
    if len(body) > LIST_BODY_MAX:
        messages += _text_messages(to, body)
        body = DEFAULT_OPTIONS_BODY
    messages.append(list_message(to, body, tenant.whatsapp.list_button_label, rows))
    return messages


# --- cards ----------------------------------------------------------------------


def _render_cards(
    to: str, body: str, cards: list[dict[str, Any]], tenant: TenantConfig
) -> tuple[list[dict], str]:
    """`(messages, body_still_unsent)`. Tries a carousel, then a single-card
    message, then degrades to a list — a refused message is worse than a plain one."""
    cards = cards[:CAROUSEL_CARDS_MAX]

    if len(cards) == 1:
        return _render_single_card(to, body, cards[0], tenant), ""

    carousel = _carousel_cards(cards)
    if carousel is not None:
        messages: list[dict] = []
        if len(body) > INTERACTIVE_BODY_MAX:
            messages += _text_messages(to, body)
            body = ""
        messages.append(carousel_message(to, body or DEFAULT_OPTIONS_BODY, carousel))
        return messages, ""

    # Can't be a carousel (a card without a picture, or mixed buttons): a
    # pick-list of the card titles keeps every choice tappable.
    options = _dedupe(
        [
            Option(label=str(c.get("title") or "").strip(), reply=str(c.get("title") or "").strip())
            for c in cards
            if str(c.get("title") or "").strip()
        ]
    )
    if not options:
        return [], body
    return _render_options(to, body or DEFAULT_OPTIONS_BODY, options, tenant), ""


def _card_buttons(card: dict[str, Any]) -> tuple[list[tuple[str, str]], list[Option]]:
    links, options = _split_rows(list(card.get("buttons") or []))
    if card.get("url") and not any(url == card["url"] for _, url in links):
        links.insert(0, ("View", str(card["url"])))
    return links, options


def _card_body(card: dict[str, Any]) -> str | None:
    title = str(card.get("title") or "").strip()
    subtitle = str(card.get("subtitle") or "").strip()
    text = "\n".join(p for p in (f"*{title}*" if title else "", subtitle) if p)
    if not text:
        return None
    lines = text.split("\n")
    if len(lines) > 3:  # Meta: up to 2 line breaks
        text = "\n".join([*lines[:2], " ".join(lines[2:])])
    return truncate(text, CAROUSEL_CARD_BODY_MAX)


def _carousel_cards(cards: list[dict[str, Any]]) -> list[CarouselCard] | None:
    """Meta: every card needs an image and the SAME button type and count."""
    if len(cards) < 2 or not all(_is_web_url(c.get("image_url")) for c in cards):
        return None
    shaped = [_card_buttons(c) for c in cards]

    if all(links for links, _ in shaped):
        return [
            CarouselCard(
                media_url=str(card["image_url"]),
                body=_card_body(card),
                url_button=(_short(links[0][0]), links[0][1]),
            )
            for card, (links, _) in zip(cards, shaped, strict=True)
        ]

    count = min(len(options) for _, options in shaped)
    if count >= 1:
        count = min(count, CAROUSEL_QUICK_REPLIES_MAX)
        built = []
        for card, (_, options) in zip(cards, shaped, strict=True):
            chosen = options[:count]
            titles = [_short(o.label) for o in chosen]
            if len(set(titles)) != len(titles):
                return None
            built.append(
                CarouselCard(
                    media_url=str(card["image_url"]),
                    body=_card_body(card),
                    quick_replies=tuple(
                        (_option_id(o, BUTTON_ID_MAX), t)
                        for o, t in zip(chosen, titles, strict=True)
                    ),
                )
            )
        ids = [qid for card in built for qid, _ in card.quick_replies]
        if len(set(ids)) != len(ids):
            # The same reply on two cards ("Book") would be ambiguous once
            # tapped; name the card in the text sent back instead.
            built = [
                CarouselCard(
                    media_url=card.media_url,
                    body=card.body,
                    quick_replies=tuple(
                        ((qid + " " + str(cards[i].get("title") or i))[:BUTTON_ID_MAX], title)
                        for qid, title in card.quick_replies
                    ),
                )
                for i, card in enumerate(built)
            ]
        return built
    return None


def _render_single_card(
    to: str, body: str, card: dict[str, Any], tenant: TenantConfig
) -> list[dict]:
    links, options = _card_buttons(card)
    card_text = _card_body(card) or ""
    text = "\n\n".join(p for p in (body, card_text) if p) or DEFAULT_OPTIONS_BODY
    image = card.get("image_url") if _is_web_url(card.get("image_url")) else None

    if options:
        if links:
            text = _append_links(text, links)
        if image and len(options) <= REPLY_BUTTONS_MAX and len(text) <= INTERACTIVE_BODY_MAX:
            titles = [_short(o.label) for o in options]
            if len(set(titles)) == len(titles):
                buttons = [
                    (_option_id(o, BUTTON_ID_MAX), t) for o, t in zip(options, titles, strict=True)
                ]
                return [reply_buttons_message(to, text, buttons, header_image_url=image)]
        return _render_options(to, text, options, tenant)

    if links:
        label, url = links[0]
        rest = links[1:]
        if rest:
            text = _append_links(text, rest)
        if len(text) <= CTA_URL_BODY_MAX:
            return [cta_url_message(to, text, _short(label), url, header_image_url=image)]
        return [*_text_messages(to, text), cta_url_message(to, label, _short(label), url)]

    return _text_messages(to, text)


# --- text -----------------------------------------------------------------------

_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.DOTALL)
_BOLD_UNDERSCORE = re.compile(r"__(?=\S)(.+?)(?<=\S)__", re.DOTALL)
_ITALIC_STAR = re.compile(r"(?<![\*\w])\*(?=\S)([^\*\n]+?)(?<=\S)\*(?![\*\w])")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
_STAR_BULLET = re.compile(r"^([ \t]*)[\*\+][ \t]+", re.MULTILINE)
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_PLACEHOLDER = "\x00B{}\x00"


def to_whatsapp_markdown(text: str) -> str:
    """Markdown → WhatsApp formatting, deterministically.

    WhatsApp bold is `*x*` (markdown's italic) and italic is `_x_`, so the two
    have to be swapped without colliding: bold spans are parked behind
    placeholders while single-asterisk italics become underscores. Headings
    become bold lines, `*`/`+` bullets become `-` (a leading `*` would read
    as bold), and `[text](url)` becomes `text: url`, which WhatsApp links.
    """
    if not text:
        return ""
    text = _MD_LINK.sub(lambda m: f"{m.group(1)}: {m.group(2)}", text)
    text = _STAR_BULLET.sub(lambda m: f"{m.group(1)}- ", text)
    parked: list[str] = []

    def _park(match: re.Match) -> str:
        parked.append(match.group(1))
        return _PLACEHOLDER.format(len(parked) - 1)

    text = _HEADING.sub(lambda m: _PLACEHOLDER.format(_store(parked, m.group(1))), text)
    text = _BOLD.sub(_park, text)
    text = _BOLD_UNDERSCORE.sub(_park, text)
    text = _ITALIC_STAR.sub(lambda m: f"_{m.group(1)}_", text)
    for index, value in enumerate(parked):
        text = text.replace(_PLACEHOLDER.format(index), f"*{value}*")
    return text


def _store(parked: list[str], value: str) -> int:
    parked.append(value.strip("*_ ").strip())
    return len(parked) - 1


def _text_messages(to: str, body: str) -> list[dict]:
    return [text_message(to, part) for part in split_text(body, TEXT_BODY_MAX)]


def split_text(body: str, limit: int) -> list[str]:
    """`body` in pieces of at most `limit`, cut at paragraph, then line, then
    word boundaries — never mid-word unless a single word is longer than `limit`."""
    body = body.strip()
    if len(body) <= limit:
        return [body] if body else []
    parts: list[str] = []
    remaining = body
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = max(window.rfind("\n\n"), -1)
        if cut < limit // 3:
            cut = window.rfind("\n")
        if cut < limit // 3:
            cut = window.rfind(" ")
        if cut < limit // 3:
            cut = limit
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        parts.append(remaining)
    return [p for p in parts if p]


def _append_links(body: str, links: list[tuple[str, str]]) -> str:
    lines = [f"{label}: {url}" for label, url in links if url not in body]
    if not lines:
        return body
    return "\n\n".join(p for p in (body, "\n".join(lines)) if p)


def _with_handoff(body: str, handoff: dict[str, Any] | None) -> str:
    destination = str((handoff or {}).get("destination") or "").strip()
    if not destination:
        return body
    digits = re.sub(r"\D", "", destination)
    if digits and digits in re.sub(r"\D", "", body):
        return body  # the model already gave the number
    line = f"You can reach our team directly on {destination}."
    return "\n\n".join(p for p in (body, line) if p)


def _short(label: str) -> str:
    return truncate(label.strip(), BUTTON_TITLE_MAX)


def _is_web_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://"))
