"""Tenant profile — the per-business configuration the brain reasons with.

In Phase 1 these come from JSON files; in Phase 4 the same models are hydrated
from Supabase rows. Nothing downstream should care which.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

WEEKDAYS: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


class DayHours(BaseModel):
    """Opening hours for one weekday, in the tenant's local timezone."""

    model_config = ConfigDict(frozen=True)

    open: time
    close: time

    @model_validator(mode="after")
    def _close_after_open(self) -> DayHours:
        if self.close <= self.open:
            raise ValueError(f"close ({self.close}) must be after open ({self.open})")
        return self


class Service(BaseModel):
    """One bookable service in the tenant's catalogue."""

    model_config = ConfigDict(frozen=True)

    slug: str
    name: str
    description: str = ""
    duration_minutes: int = Field(default=60, gt=0, le=8 * 60)
    price_usd: float | None = None
    emergency: bool = False
    aliases: list[str] = Field(default_factory=list)
    #: Cal.com event-type override for this one service. When unset, booking
    #: falls back to `BookingSettings.event_type_id` (the tenant-wide
    #: multiple-duration event type) — see `app/tools/booking/calcom.py`.
    event_type_id: int | None = None

    def matches(self, text: str) -> bool:
        needle = text.strip().lower()
        if not needle:
            return False
        candidates = {self.slug.lower(), self.name.lower(), *(a.lower() for a in self.aliases)}
        return any(needle == c or needle in c or c in needle for c in candidates)


class EmergencyPolicy(BaseModel):
    """Trade-specific danger patterns plus what to do when one fires."""

    model_config = ConfigDict(frozen=True)

    escalation_phone: str
    keywords: list[str] = Field(default_factory=list)
    holding_message: str = (
        "That sounds like it could be dangerous. Stay safe — I'm getting you to "
        "someone on call right now."
    )
    alert_template: str = (
        "EMERGENCY from {customer_name} ({customer_phone}): {reason}. Caller is on the line."
    )
    #: Kill switch for Vapi warm transfer (Phase 3). Voice escalations still
    #: alert `escalation_phone` by SMS either way; this only controls whether
    #: the assistant is allowed to promise — and attempt — a live handoff.
    allow_warm_transfer: bool = True
    #: Phrases that mean "this needs a person, not the bot" (billing
    #: disputes, refunds, "let me speak to a manager"). Same matcher as
    #: `keywords`, run before the model, but NOT an emergency: no safety line,
    #: and the flag lasts one turn instead of the whole call. It exists
    #: because a model told "hand this to staff" in a long prompt will
    #: sometimes *say* "I'll pass this on" without calling escalate — measured
    #: at 1 in 4, then 1 in 6 with a stronger prompt — and that is a promise
    #: nobody keeps. A matched phrase puts the instruction at the top of that
    #: turn's rules, the mechanism that keeps the gas-leak path reliable.
    handoff_keywords: list[str] = Field(default_factory=list)
    #: Where an escalation alert goes — every listed channel fires, in
    #: parallel, each isolated from the others (app/tools/messaging/alerts.py).
    #: "sms" texts `escalation_phone` via the tenant's notifier; "slack" and
    #: "ntfy" read their destination from the tenant's Vault secrets.
    alert_channels: list[Literal["sms", "slack", "ntfy"]] = Field(default_factory=lambda: ["sms"])


class BookingSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    #: "stub" has no external calendar — it's not fake once the backing
    #: store is Supabase (Phase 4): durable jobs, DB-backed conflict
    #: detection, just no sync to a real calendar. There is deliberately no
    #: separate "supabase" option — that would be the same provider under a
    #: second name, the two-sources-of-truth trap Phase 3 already removed
    #: `booking_provider` for (see CLAUDE.md).
    #: "none" (Phase 9.6) is "no calendar connected": the booking tools are
    #: not bound at all, and the prompt tells the model to take the caller's
    #: details and hand them to staff instead (`native_tools_for`,
    #: `render_system_prompt`). It is what new bots and every template start
    #: on. "stub" stays the model default only so configs written before 9.6
    #: — and the whole test suite — keep their meaning; the panel no longer
    #: offers it.
    provider: Literal["none", "stub", "google", "calcom", "mcp_calcom"] = "stub"
    calendar_id: str | None = None
    #: Cal.com only: the tenant-wide event type, normally configured with
    #: multiple durations enabled so one event type serves every service.
    #: A service can override this with its own `Service.event_type_id`.
    event_type_id: int | None = None
    #: Maps our logical field names ("address", "notes") to this tenant's
    #: Cal.com custom booking-field slugs. Empty by default — an unmapped
    #: field is simply omitted from `bookingFieldsResponses` rather than
    #: guessed, since a wrong slug 400s the whole booking.
    booking_field_map: dict[str, str] = Field(default_factory=dict)
    #: Whether `book_job` must collect a street address. Trades that travel to
    #: the customer need it; a hotel booking a guest's own room does not.
    require_address: bool = True
    #: NOTE: for `provider == "calcom"`, `slot_granularity_minutes` and
    #: `lead_time_hours` below are advisory / prompt-only — Cal.com's own
    #: event-type schedule is what actually governs availability. Editing
    #: them will not change what `check_availability` returns for that tenant.
    slot_granularity_minutes: int = Field(default=30, gt=0, le=240)
    lead_time_hours: int = Field(default=2, ge=0, le=24 * 14)
    horizon_days: int = Field(default=10, gt=0, le=90)
    max_slots_returned: int = Field(default=3, gt=0, le=10)
    #: Hand the caller a four-digit reference (1000, 1001, ... restarting
    #: each date) they can quote to change or cancel.
    #:
    #: **On for every bot**, including the stub provider: the number is the
    #: job's position among that date's bookings in *our* `jobs` table
    #: (`app/tools/booking/reference.py`), never anything a calendar hands
    #: back, so it is provider-independent by construction — Cal.com, the
    #: stub, and any future Calendly/Google provider all behave identically.
    #: There is no compatibility subset to gate on.
    #:
    #: Derived rather than stored, so enabling it needs no migration and no
    #: backfill: bookings made before this existed already *have* a
    #: reference, they were simply never told it. Left as a field so a bot
    #: whose callers shouldn't hear one can turn it off.
    reference_ids: bool = True


class NotificationSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: Literal["stub", "twilio"] = "stub"
    from_number: str | None = None
    confirmation_template: str = (
        "{business_name}: you're booked for {service} on {when}. "
        "Address: {address}. Reply to this text if anything changes."
    )


class VoiceSettings(BaseModel):
    """How this tenant sounds (Phase 2).

    Deliberately config, never code: changing the voice — or the TTS provider
    entirely — is an edit here plus a re-run of `scripts/provision_vapi.py`.
    Phase 4 voice cloning slots in the same way, since a clone is just another
    `voice_id` on the same provider.
    """

    model_config = ConfigDict(frozen=True)

    provider: Literal["cartesia", "vapi", "11labs", "playht", "deepgram", "azure", "openai"] = (
        "cartesia"
    )
    #: None means "inherit CARTESIA_DEFAULT_VOICE_ID" (resolved at provisioning).
    voice_id: str | None = None
    model: str = "sonic-2"
    speed: float = Field(default=1.0, gt=0.0, le=2.0)


class VapiSettings(BaseModel):
    """Per-tenant Vapi wiring, written back by the provisioning script."""

    model_config = ConfigDict(frozen=True)

    assistant_id: str | None = None
    phone_number_id: str | None = None
    #: Cost guard — caps a runaway test call.
    max_duration_seconds: int = Field(default=600, gt=0, le=43200)
    silence_timeout_seconds: int = Field(default=20, ge=5, le=120)


class KnowledgeSettings(BaseModel):
    """Per-bot RAG knowledge base (Phase 9 Part C).

    `enabled` is the seam `app/tools/registry.py::native_tools_for` has been
    a deliberate no-op waiting for since Phase 1 — a bot with this off pays
    nothing extra (`search_knowledge` is never bound, the fixed prompt-token
    floor is unchanged). `top_k`/`min_similarity` tune retrieval quality per
    bot; `max_chunks` is a per-tenant quota against the free-tier ceiling —
    Supabase's own storage limit is shared across every tenant, so one bot
    uploading an unbounded corpus would starve every other tenant's quota.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    top_k: int = Field(default=4, gt=0, le=20)
    min_similarity: float = Field(default=0.35, ge=0.0, le=1.0)
    max_chunks: int = Field(default=5000, gt=0)


class ChatSettings(BaseModel):
    """Widget presentation + origin policy (Phase 5).

    Everything here is display-only — it never reaches the graph. The brain
    doesn't know a widget exists; this just tells `/chat/session` what to hand
    back and `/chat` which origins may hold a session token for this tenant.
    """

    model_config = ConfigDict(frozen=True)

    #: Empty = any origin may use this tenant's widget key (the dev default —
    #: see content/README.md). A production tenant should set this.
    allowed_origins: list[str] = Field(default_factory=list)
    accent_color: str = "#0f766e"
    launcher_label: str = "Chat with us"
    quick_replies: bool = True
    #: None falls back to the tenant's own `greeting`.
    greeting: str | None = None
    #: Phase 9.2 — the `FlowNode.id` whose buttons render under the greeting,
    #: before the visitor has typed anything (the "persistent menu"). When
    #: set, those buttons REPLACE the `services`-derived quick-reply chips
    #: above, since an operator who authored a menu meant it; when unset,
    #: everything behaves exactly as it did before 9.2. Display-only, which
    #: is why it lives here and `flows` itself doesn't.
    menu_flow: str | None = None


_MCP_SERVER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
#: Phase 9 Part B — same reasoning as `_MCP_SERVER_NAME_RE`: `tenant_id`
#: becomes a checkpointer thread-id prefix (`f"{tenant}:vapi:{call.id}"`), a
#: Vault secret prefix (`<tenant_id>::<key>`), and a `content/tenants/`
#: filename. Unvalidated it's a real hazard, and the admin create route
#: (Step B4) is the first thing that would ever accept an operator-typed,
#: hostile one — a JSON-authored tenant id was previously trusted by
#: construction (only ever hand-written by whoever owns the repo).
_TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")


class McpServerConfig(BaseModel):
    """Phase 6 — one MCP server this tenant is allowed to use."""

    model_config = ConfigDict(frozen=True)

    name: str
    enabled: bool = True
    transport: Literal["http", "stdio"] = "http"
    url: str | None = None
    #: May contain literal `${secret}`, substituted from `auth_secret_ref`'s
    #: vault value at connect time (app/mcp/connections.py) — needed because
    #: some hosted MCP servers (e.g. Tavily) take their key as a URL query
    #: parameter, not a header.
    headers: dict[str, str] = Field(default_factory=dict)
    #: Empty = every tool the server offers. The per-tenant scalpel against
    #: `Settings.mcp_max_tools`'s blunt cap.
    tool_allowlist: list[str] = Field(default_factory=list)
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    # Secret *references* only — resolved from the vault at load time, never inlined.
    auth_secret_ref: str | None = None
    #: "secret" (default) is the `${secret}`-substitution shape above. "oauth"
    #: (Phase 9 Part A) is Cal.com's hosted MCP server specifically — the
    #: bearer is resolved at connect time from `app/mcp/oauth.py`'s headless
    #: refresh flow instead, and `auth_secret_ref` is ignored. Not exposed to
    #: tenant-authored `mcp_servers` JSON today: `McpBookingProvider`
    #: constructs this config in code, never from tenant config, the same way
    #: it never becomes a model-facing tool (plan §9 "Why the swap is at the
    #: provider layer").
    auth: Literal["secret", "oauth"] = "secret"

    @field_validator("name")
    @classmethod
    def _legal_tool_prefix(cls, value: str) -> str:
        """Load-bearing, not cosmetic: with `tool_name_prefix=True` this name
        becomes part of every tool name the server offers, and every LLM
        provider rejects a tool name outside `^[a-zA-Z0-9_-]{1,64}$` by 400ing
        the *entire request* — not just the MCP call. A server named
        "my server" would silently break every turn for that tenant,
        including booking. Fail here, at config load, instead."""
        if not _MCP_SERVER_NAME_RE.match(value):
            raise ValueError(
                f"mcp server name {value!r} must match {_MCP_SERVER_NAME_RE.pattern} "
                "— it becomes part of every tool name this server offers"
            )
        return value

    @model_validator(mode="after")
    def _transport_has_its_endpoint(self) -> McpServerConfig:
        """Fail at config load, not mid-call — same reasoning as
        `TenantConfig._calcom_tenants_declare_event_types`."""
        if self.transport == "http" and not self.url:
            raise ValueError(f"mcp server {self.name!r} has transport 'http' but no url")
        if self.transport == "stdio" and not self.command:
            raise ValueError(f"mcp server {self.name!r} has transport 'stdio' but no command")
        return self


_REST_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_REST_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_SECRET_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


class RestToolParam(BaseModel):
    """One argument the model fills in when it calls a REST tool."""

    model_config = ConfigDict(frozen=True)

    name: str
    type: Literal["string", "number", "integer", "boolean"] = "string"
    #: Where the value goes: a `{name}` placeholder in the URL path, the query
    #: string, or a field of the JSON body (POST/PUT/PATCH only).
    location: Literal["path", "query", "body"] = "query"
    required: bool = True
    #: What the model reads to know what to put here — the most important
    #: field on the whole tool.
    description: str = ""

    @field_validator("name")
    @classmethod
    def _legal_name(cls, value: str) -> str:
        if not _REST_PARAM_NAME_RE.match(value):
            raise ValueError(f"parameter name {value!r} must match {_REST_PARAM_NAME_RE.pattern}")
        return value


class RestToolConfig(BaseModel):
    """Phase 9.6 — an HTTP endpoint this bot may call as a tool.

    The long tail beside MCP (CLAUDE.md convention #2): anything with an HTTP
    API becomes a tool without anyone writing code. The model sees it as
    `api_<name>`. Every safety property is enforced in
    `app/external/rest.py`, not here: private addresses are refused at call
    time, redirects are never followed, the credential is substituted from
    Vault at call time and never logged, and the response reaches the model
    truncated and marked as untrusted data.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    enabled: bool = True
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    #: https only. May contain `{param}` placeholders for `location: "path"`
    #: params, and `${secret}` (e.g. an API key in the query string).
    url: str
    #: Values may contain `${secret}`, e.g. `"Authorization": "Bearer ${secret}"`.
    headers: dict[str, str] = Field(default_factory=dict)
    #: The Vault key `${secret}` is read from — a reference, never the value.
    auth_secret_ref: str | None = None
    params: list[RestToolParam] = Field(default_factory=list)
    timeout_seconds: float = Field(default=8.0, gt=0, le=30)

    @property
    def tool_name(self) -> str:
        return f"api_{self.name}"

    @field_validator("name")
    @classmethod
    def _legal_name(cls, value: str) -> str:
        """It becomes part of a tool name, and every LLM provider rejects the
        whole request for an illegal one — fail at config load instead."""
        if not _REST_TOOL_NAME_RE.match(value):
            raise ValueError(f"REST tool name {value!r} must match {_REST_TOOL_NAME_RE.pattern}")
        return value

    @field_validator("url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("REST tool URLs must start with https://")
        return value

    @field_validator("auth_secret_ref")
    @classmethod
    def _legal_secret_ref(cls, value: str | None) -> str | None:
        if value is not None and not _SECRET_REF_RE.match(value):
            raise ValueError(f"secret name {value!r} must match {_SECRET_REF_RE.pattern}")
        return value

    @model_validator(mode="after")
    def _params_fit_the_request(self) -> RestToolConfig:
        names = [p.name for p in self.params]
        if len(names) != len(set(names)):
            raise ValueError(f"REST tool {self.name!r} has duplicate parameter names")
        for param in self.params:
            if param.location == "path" and "{" + param.name + "}" not in self.url:
                raise ValueError(
                    f"path parameter {param.name!r} has no {{{param.name}}} in the URL"
                )
            if param.location == "body" and self.method in ("GET", "DELETE"):
                raise ValueError(
                    f"parameter {param.name!r} is a body field, but {self.method} has no body"
                )
        uses_secret = "${secret}" in self.url or any(
            "${secret}" in v for v in self.headers.values()
        )
        if uses_secret and not self.auth_secret_ref:
            raise ValueError(f"REST tool {self.name!r} uses ${{secret}} but names no secret")
        return self


_LINK_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


class TenantLink(BaseModel):
    """One entry in a tenant's button catalog (Phase 9.1, extended in 9.2).

    The model picks *slugs*, never a URL — `offer_actions`
    (app/tools/action_tools.py) resolves slug -> this row server-side, so the
    model can never emit a URL it made up. Phase 9.2 makes this catalog the
    single source of button truth for four render targets at once (the
    greeting menu, a flow node's buttons, `offer_actions`, and a card's own
    buttons), which is why a button is declared here once rather than inline
    at each site — `🏠 Main Menu` appears in eight flows and is written down
    exactly once.

    Four types:

    * `link` — opens `url` in a new tab.
    * `handoff` — needs no `url`: sends a canned phrase, which the model
      answers by calling the existing `escalate` tool, reusing that whole
      path (SMS alert, `Escalation` row, the `handoff` artifact).
    * `reply` — sends `value` (or `label`) back as an ordinary user message,
      i.e. an LLM turn. The "postback" of a chat platform, minus the flow
      engine: use it where an answer genuinely needs the model (open-ended
      capture, a question with no fixed reply).
    * `flow` — jumps straight to `flow`'s `FlowNode`, deterministically,
      with **no LLM request at all** (app/flows/render.py). This is the one
      that makes a `Main Menu` button a certainty rather than a probability.
    """

    model_config = ConfigDict(frozen=True)

    slug: str
    label: str
    url: str | None = None
    #: `type="reply"` only — the text sent as a user message when clicked.
    #: None means "send the label", which is what a chip has always done
    #: (see widget/src/QuickReplies.tsx). Set it when the visible label is
    #: emoji-laden or terse enough that echoing it back reads badly.
    value: str | None = None
    #: `type="flow"` only — the `FlowNode.id` this button jumps to.
    #: Existence is checked by `TenantConfig._flow_buttons_resolve`, not
    #: here: a link can't see its own tenant's flow list.
    flow: str | None = None
    description: str = ""
    type: Literal["link", "handoff", "reply", "flow"] = "link"

    @field_validator("slug")
    @classmethod
    def _legal_slug(cls, value: str) -> str:
        if not _LINK_SLUG_RE.match(value):
            raise ValueError(f"link slug {value!r} must match {_LINK_SLUG_RE.pattern}")
        return value

    @model_validator(mode="after")
    def _link_type_needs_its_target(self) -> TenantLink:
        if self.type == "link" and not self.url:
            raise ValueError(f"link {self.slug!r} has type 'link' but no url")
        if self.type == "flow" and not self.flow:
            raise ValueError(f"link {self.slug!r} has type 'flow' but no flow")
        if self.url and not (self.url.startswith("http://") or self.url.startswith("https://")):
            raise ValueError(f"link {self.slug!r}'s url must be http(s): {self.url!r}")
        return self

    def reply_text(self) -> str:
        """What a `reply`/`handoff` click sends back as a user message."""
        return self.value or self.label


class FlowNode(BaseModel):
    """Phase 9.2 — one scripted step: fixed text plus buttons, nothing else.

    A node is deliberately a *leaf*. It cannot collect input, branch, or hold
    state — branching is what its buttons are, and anything needing
    open-ended capture (a name, a zip code, a phone number) is a `reply`
    button that hands control back to the model, which is far better at that
    than a rigid form would be. That constraint is what keeps the whole
    engine ~150 lines instead of a second state machine living beside
    LangGraph's.

    `say` is rendered **verbatim** to the visitor — it is not a prompt, and
    no model ever sees it before it's shown. `description` is the opposite:
    it's what the model reads in "Flows you can start" to decide whether to
    call `start_flow` for this node.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    say: str
    #: `TenantLink.slug`s, rendered as buttons in exactly this order.
    buttons: list[str] = Field(default_factory=list)
    description: str = ""

    @field_validator("id")
    @classmethod
    def _legal_id(cls, value: str) -> str:
        # Same shape as a link slug: it travels in a `flow:<id>` postback
        # string and is rendered into the system prompt.
        if not _LINK_SLUG_RE.match(value):
            raise ValueError(f"flow id {value!r} must match {_LINK_SLUG_RE.pattern}")
        return value


class UiSettings(BaseModel):
    """What a bot may render in chat, and what it's allowed to link to.

    Every flag here defaults **on**. That's the whole design goal: a new bot
    should be able to offer buttons, quick replies, menus and card
    carousels from its AI prompt alone, with nothing configured. These are
    kill switches for the rare bot that shouldn't have them, not opt-ins to
    a feature.

    That is a deliberate reversal of Phase 9.1's "the model never emits a
    URL" rule, and worth being clear-eyed about: the slug indirection
    existed so a URL arriving from a poisoned knowledge chunk or a hostile
    tool result could never become a clickable button on a client's own
    website. Two things replace it:

    * scheme validation, always, everywhere (`app/flows/urls.py`) — a
      `javascript:` or `data:` href never renders regardless of settings;
    * `allowed_hosts`, per tenant — empty means any http(s) host (the
      zero-config default), a non-empty list pins exactly which hosts may
      appear (exact, or `*.suffix`).

    A button that names a `links` catalog slug bypasses `allowed_hosts`
    entirely, since an operator authored it. The allowlist constrains the
    model, never the operator.
    """

    model_config = ConfigDict(frozen=True)

    #: The model may call `offer_actions` to render buttons it composed
    #: itself. Off means it can still offer *catalog* buttons, if the tenant
    #: declared any — the tool stays bound either way.
    buttons: bool = True
    #: The model may call `offer_cards` to render an image carousel.
    cards: bool = True
    allowed_hosts: list[str] = Field(default_factory=list)
    max_cards: int = Field(default=10, gt=0, le=25)
    #: Run one real model turn as the chat panel opens, instead of showing
    #: the static `greeting` string. That's what lets a bot's opening menu
    #: come from its prompt rather than from `chat.menu_flow` — the model
    #: can't produce buttons without a turn to produce them in. Costs one
    #: LLM request per visitor who opens the widget, including those who
    #: never type anything; turn it off for a high-traffic embed where the
    #: static greeting is enough.
    opening_turn: bool = True
    #: Show a small live visual of each tool call (name, MCP server, a
    #: spinner, then ✓/✗ and how long it took) on chat, voice, both or
    #: neither. Never spoken, and never shows arguments or results — those
    #: carry guest details and SQL (app/brain/tool_activity.py). Off by
    #: default: it's a demo/debug aid, not something a hotel guest needs.
    show_tool_calls: Literal["none", "chat", "voice", "both"] = "none"


class ChannelToggle(BaseModel):
    """A nested object rather than a bare bool, deliberately — Phase 9.3's
    voice tester needs somewhere to hang `stt_provider`-shaped fields off
    `channels.voice` without a second schema change."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True


class VoiceChannelToggle(ChannelToggle):
    """`channels.voice`, plus the public "Share voice agent" link.

    `public_link` is OFF by default, unlike the chat share link, for a money
    reason: `/bot/{widget_key}/voice` is addressed by the widget key, which is
    public by construction (it sits in every client's page source), and every
    minute on it bills Deepgram + Cartesia. On by default would mean anyone
    who has read one client's HTML can run up that client's voice bill.
    """

    public_link: bool = False


class ChannelSettings(BaseModel):
    """Phase 9.1 — per-channel kill switches. Defaults true/true, so no
    existing tenant's behaviour changes and no test needs updating."""

    model_config = ConfigDict(frozen=True)

    chat: ChannelToggle = Field(default_factory=ChannelToggle)
    voice: VoiceChannelToggle = Field(default_factory=VoiceChannelToggle)

    @field_validator("voice", mode="before")
    @classmethod
    def _accept_a_plain_toggle(cls, value: object) -> object:
        # `voice` was a bare `ChannelToggle` before `public_link` existed;
        # code (and tests) that still build one must keep working.
        if isinstance(value, ChannelToggle) and not isinstance(value, VoiceChannelToggle):
            return VoiceChannelToggle(enabled=value.enabled)
        return value


_META_ID_RE = re.compile(r"^\d{5,32}$")


class WhatsAppSettings(BaseModel):
    """Phase 9.5 — this bot's WhatsApp number (Meta Cloud API).

    Off by default, so every existing bot inherits a disabled section with no
    edit. `hosting` is the Option A / Option B switch (plans/phase9.5-whatsapp-
    deployment.md): "platform" means the number is registered in OUR Meta
    business portfolio and sends with our shared system-user token unless the
    bot has its own; "client" means the number lives in the client's own
    portfolio, connected through Embedded Signup, and sends ONLY with that
    client's token from Vault — never a shared fallback, which would send as
    the wrong business (app/channels/whatsapp_tokens.py).

    `phone_number_id` is the routing key, never `display_phone_number`: it is
    what Meta's webhook carries, and two bots claiming one is a cross-tenant
    leak, so lookups fail closed on ambiguity (app/tenancy/repository.py).
    Rides inside the `config` JSONB (outside `_TENANT_COLUMNS`), so no
    migration.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    hosting: Literal["platform", "client"] = "platform"
    phone_number_id: str | None = None
    #: Digits only, for display and the wa.me link. Never routed on.
    display_phone_number: str | None = None
    #: The WABA id — Meta renamed it the "Messaging account" (Sep 2026).
    #: Holds templates, billing and the webhook subscription.
    messaging_account_id: str | None = None
    #: Meta's new per-number WhatsApp account (WAAC) id. Not issued until
    #: Meta's "Phase 2" (H1 2027); required in API paths from "Phase 3"
    #: (H1 2028). Stored now so that cutover is data, not a migration.
    whatsapp_account_id: str | None = None
    #: Numbers this bot used to answer on (Option A → B, path B1). Inbound on
    #: one gets a fixed "we've moved" reply, never a model turn.
    previous_phone_number_ids: list[str] = Field(default_factory=list)
    #: Option B only: the client's WhatsApp Business app stays live on the
    #: same number, so staff replies there pause the bot.
    coexistence: bool = False
    human_pause_minutes: int = Field(default=30, ge=1, le=1440)
    #: Silence that ends a conversation; the next message starts a new
    #: session and a new thread. 24h matches Meta's customer service window.
    session_idle_hours: int = Field(default=24, ge=1, le=168)
    #: Spend caps — a public number billed per message is a spend hole.
    max_turns_per_user_per_hour: int = Field(default=30, ge=1, le=1000)
    max_turns_per_day: int = Field(default=2000, ge=1, le=1_000_000)
    #: A delivery older than this (Meta replays after an outage) is answered
    #: with an apology prefix rather than as if it were asked just now.
    stale_after_minutes: int = Field(default=10, ge=1, le=1380)
    #: The tap-to-open label on a WhatsApp list message (Meta: max 20 chars).
    list_button_label: str = Field(default="Options", min_length=1, max_length=20)

    @field_validator(
        "phone_number_id", "messaging_account_id", "whatsapp_account_id", "display_phone_number"
    )
    @classmethod
    def _meta_id_digits(cls, value: str | None) -> str | None:
        if value is not None and not _META_ID_RE.match(value):
            raise ValueError(f"{value!r} must be digits only (Meta ids and E.164 digits, no '+')")
        return value

    @field_validator("previous_phone_number_ids")
    @classmethod
    def _previous_ids_digits(cls, value: list[str]) -> list[str]:
        bad = [v for v in value if not _META_ID_RE.match(v)]
        if bad:
            raise ValueError(f"previous_phone_number_ids must be digits only: {bad}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> WhatsAppSettings:
        if self.enabled and self.phone_number_id is None:
            raise ValueError("whatsapp.enabled needs whatsapp.phone_number_id")
        if self.coexistence and self.hosting != "client":
            raise ValueError(
                "whatsapp.coexistence is only possible on hosting 'client' (Option B) — "
                "a number in our own portfolio has no WhatsApp Business app on it"
            )
        if self.phone_number_id is not None and self.phone_number_id in (
            self.previous_phone_number_ids
        ):
            raise ValueError("whatsapp.phone_number_id is also listed as a previous number")
        return self

    def routes(self, phone_number_id: str) -> Literal["live", "moved"] | None:
        """How this bot answers a message sent to `phone_number_id`."""
        if phone_number_id == self.phone_number_id:
            return "live"
        if phone_number_id in self.previous_phone_number_ids:
            return "moved"
        return None


class TenantConfig(BaseModel):
    """Everything the brain needs to serve one business."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    name: str
    trade: str
    #: Phase 9.4: the operating timezone for this business. Governs which
    #: slots `check_availability` offers and how every time is spoken. For a
    #: Cal.com-connected tenant this must match the Cal.com *schedule's*
    #: timezone — and that account's *profile* timezone too, which is a
    #: separate setting that only controls how the dashboard displays what
    #: was booked (see the CLAUDE.md gotcha). The admin panel warns on drift.
    timezone: str = "Asia/Karachi"
    #: The business's country dialling code, used to turn a caller's national
    #: number (`0333 3333333`) into E.164. Unset falls back to a small
    #: timezone -> dial-code table (`app/tools/formatting.py::dial_code_for`)
    #: so a tenant that never sets it still gets its own country rather than
    #: a hardcoded `+1` — which is what silently stored a Karachi caller as
    #: `+10333333333`, a number nobody can ring back.
    dial_code: str | None = Field(default=None, pattern=r"^\+\d{1,4}$")
    #: "archived" (Phase 9 Part B) is a soft-delete: `resolve_tenant_id`
    #: refuses to serve one on any channel, but every row survives until an
    #: explicit, separately-confirmed purge. Not the same as "paused" —
    #: paused is a business's own temporary closure (still fully configured,
    #: still visible in the panel's main list); archived is the panel's
    #: lifecycle state for "this bot shouldn't exist as a live thing anymore".
    status: Literal["active", "paused", "onboarding", "archived"] = "active"

    phone_numbers: list[str] = Field(default_factory=list)
    widget_keys: list[str] = Field(default_factory=list)

    #: The opening line, said the instant a call or chat starts — no model
    #: involved, so it costs no latency. Edited on the AI Prompt tab since
    #: Phase 9.6, not Config. Empty falls back to `opening_line`'s default,
    #: so no channel is ever left with nothing to say.
    greeting: str = ""
    #: Phase 9.6: no longer edited anywhere — a bot's personality belongs in
    #: its prompt. Kept so configs that still carry one keep rendering it
    #: through `${persona}` rather than silently losing it.
    persona: str = ""
    #: Full replacement for content/system-prompt.md's shared ${placeholder}
    #: template, scoped to this tenant only (Phase 8 admin panel's "AI
    #: Prompt" tab). Still run through the same safe_substitute() call
    #: (app/brain/prompts/system.py), so placeholders left in the override
    #: text keep resolving live; None or "" falls back to the shared file.
    system_prompt_override: str | None = None
    hours: dict[str, DayHours | None] = Field(default_factory=dict)
    services: list[Service] = Field(default_factory=list)
    emergency: EmergencyPolicy
    booking: BookingSettings = Field(default_factory=BookingSettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    vapi: VapiSettings = Field(default_factory=VapiSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    mcp_servers: list[McpServerConfig] = Field(default_factory=list)
    #: Phase 9.6 — HTTP endpoints this bot may call as tools. Rides in the
    #: `config` JSONB (outside `_TENANT_COLUMNS`), so no migration.
    rest_tools: list[RestToolConfig] = Field(default_factory=list)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)
    #: Phase 9.1 — the catalog `offer_actions` resolves slugs against. Round-
    #: trips inside the `config` JSONB automatically (it's outside
    #: `_TENANT_COLUMNS` in app/tenancy/sync.py), so sync.py and
    #: supabase_repository.py need no changes for this field.
    links: list[TenantLink] = Field(default_factory=list)
    channels: ChannelSettings = Field(default_factory=ChannelSettings)
    #: Phase 9.2 — scripted, deterministic steps. Like `links` above, these
    #: ride inside the `config` JSONB automatically (they're outside
    #: `_TENANT_COLUMNS` in app/tenancy/sync.py), so no migration, and
    #: sync.py / supabase_repository.py / the draft-deploy path need no
    #: changes at all.
    flows: list[FlowNode] = Field(default_factory=list)
    ui: UiSettings = Field(default_factory=UiSettings)
    #: Phase 9.5 — this bot's WhatsApp number. JSONB, no migration.
    whatsapp: WhatsAppSettings = Field(default_factory=WhatsAppSettings)
    #: What to do when `system_prompt_override` is set but omits the
    #: `${links}` / `${flows}` / `${cards_rule}` placeholders — the normal
    #: case for a prompt pasted in from another platform, which is exactly
    #: when a bot most needs its button catalog described to the model.
    #: `"auto_append"` adds any missing section to the end of the rendered
    #: prompt; `"placeholder_only"` appends no catalog section and relies on
    #: the admin panel's warning banner to tell the operator.
    #: Scoped to the *catalog* sections only — the current date/time is
    #: always corrected or appended regardless of this setting, because a
    #: prompt stating the wrong day is a correctness bug rather than a
    #: missed feature. See app/brain/prompts/system.py::_with_live_time.
    prompt_augmentation: Literal["auto_append", "placeholder_only"] = "auto_append"

    @property
    def opening_line(self) -> str:
        """What every channel says first. Never empty."""
        return (self.greeting or "").strip() or (
            f"Hi, thanks for contacting {self.name}. How can I help you today?"
        )

    @property
    def has_calendar(self) -> bool:
        """False when no calendar is connected (`booking.provider == "none"`),
        in which case nothing may offer, make, move or cancel a booking."""
        return self.booking.provider != "none"

    @field_validator("tenant_id")
    @classmethod
    def _legal_tenant_id(cls, value: str) -> str:
        if not _TENANT_ID_RE.match(value):
            raise ValueError(
                f"tenant_id {value!r} must match {_TENANT_ID_RE.pattern} — it becomes a "
                "checkpointer thread-id prefix, a Vault secret prefix and a "
                "content/tenants/ filename"
            )
        return value

    @field_validator("hours")
    @classmethod
    def _known_weekdays(cls, value: dict[str, DayHours | None]) -> dict[str, DayHours | None]:
        unknown = set(value) - set(WEEKDAYS)
        if unknown:
            raise ValueError(f"unknown weekday keys: {sorted(unknown)}")
        return value

    @field_validator("timezone")
    @classmethod
    def _real_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            # ZoneInfoNotFoundError subclasses KeyError, which Pydantic does
            # NOT catch and wrap into a ValidationError the way it does
            # ValueError/TypeError/AssertionError — left alone, a bad
            # timezone through any live API (Phase 8's admin write path is
            # the first thing that actually exposes this) would 500 instead
            # of producing the clean 422 every other validator here does.
            raise ValueError(f"unknown timezone: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _unique_service_slugs(self) -> TenantConfig:
        slugs = [s.slug for s in self.services]
        if len(slugs) != len(set(slugs)):
            raise ValueError("service slugs must be unique within a tenant")
        return self

    @model_validator(mode="after")
    def _unique_link_slugs(self) -> TenantConfig:
        slugs = [link.slug for link in self.links]
        if len(slugs) != len(set(slugs)):
            raise ValueError("link slugs must be unique within a tenant")
        return self

    @model_validator(mode="after")
    def _unique_flow_ids(self) -> TenantConfig:
        ids = [flow.id for flow in self.flows]
        if len(ids) != len(set(ids)):
            raise ValueError("flow ids must be unique within a tenant")
        return self

    @model_validator(mode="after")
    def _flow_buttons_resolve(self) -> TenantConfig:
        """Every cross-reference between links, flows and the menu points at
        something that exists.

        This has to live on the parent: a `TenantLink` can't see the flow
        list and a `FlowNode` can't see the catalog. A dangling reference is
        a dead button — silent, since `resolve_buttons` drops unknown slugs
        with a warning rather than failing a live turn (correct at runtime,
        useless as feedback). Catching it here instead means the admin panel
        422s with a `loc` path pointing at the exact field, which is the
        whole point of Phase 8's "Pydantic is the entire validation layer".
        """
        slugs = {link.slug for link in self.links}
        flow_ids = {flow.id for flow in self.flows}

        for link in self.links:
            if link.type == "flow" and link.flow not in flow_ids:
                raise ValueError(
                    f"link {link.slug!r} points at flow {link.flow!r}, which does not exist"
                )
        for flow in self.flows:
            unknown = [slug for slug in flow.buttons if slug not in slugs]
            if unknown:
                raise ValueError(f"flow {flow.id!r} references unknown link slugs: {unknown}")
        if self.chat.menu_flow is not None and self.chat.menu_flow not in flow_ids:
            raise ValueError(
                f"chat.menu_flow is {self.chat.menu_flow!r}, which is not a declared flow"
            )
        return self

    @model_validator(mode="after")
    def _calcom_tenants_declare_event_types(self) -> TenantConfig:
        """Fail at config load, not mid-call, when a calcom tenant has no way
        to know which event type to book against. Applies to `"mcp_calcom"`
        too — `McpBookingProvider` resolves the event type the same way
        `CalcomBookingProvider` does (`_event_type_for`), transport is the
        only difference between the two."""
        if self.booking.provider not in ("calcom", "mcp_calcom"):
            return self
        if self.booking.event_type_id is None and any(
            s.event_type_id is None for s in self.services
        ):
            raise ValueError(
                f"booking.provider is {self.booking.provider!r} but booking.event_type_id "
                "is unset and some services have no event_type_id override — every "
                "service needs either a tenant-wide booking.event_type_id or its own "
                "event_type_id"
            )
        return self

    # --- helpers -----------------------------------------------------------

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def hours_for(self, day: date) -> DayHours | None:
        return self.hours.get(WEEKDAYS[day.weekday()])

    def is_open_at(self, moment: datetime) -> bool:
        hours = self.hours_for(moment.date())
        return bool(hours and hours.open <= moment.timetz().replace(tzinfo=None) < hours.close)

    def find_service(self, text: str) -> Service | None:
        """Best-effort service lookup from whatever the caller said."""
        if not text:
            return None
        for service in self.services:
            if service.slug.lower() == text.strip().lower():
                return service
        for service in self.services:
            if service.matches(text):
                return service
        # Last resort: stem-ish token overlap, so "my lights keep flickering"
        # still finds "lighting-install". The model gets the catalogue back on a
        # miss, so a wrong guess here is recoverable but a silent one isn't.
        tokens = _stems(text)
        best, best_score = None, 0
        for service in self.services:
            haystack = " ".join([service.slug, service.name, *service.aliases])
            score = len(tokens & _stems(haystack))
            if score > best_score:
                best, best_score = service, score
        return best

    def service_by_slug(self, slug: str) -> Service | None:
        return next((s for s in self.services if s.slug == slug), None)

    def hours_summary(self) -> str:
        parts = []
        for day in WEEKDAYS:
            hours = self.hours.get(day)
            label = day[:3].capitalize()
            parts.append(
                f"{label} closed"
                if hours is None
                else f"{label} {hours.open:%H:%M}-{hours.close:%H:%M}"
            )
        return ", ".join(parts)


def _stems(text: str) -> set[str]:
    """Crude 4-char stems — enough to tie "lights" to "lighting" without a stemmer."""
    return {word[:4] for word in re.findall(r"[a-z]{3,}", text.lower())}
