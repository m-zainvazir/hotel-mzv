# Phase 9.5 — WhatsApp deployment (Meta Cloud API, Option A now, Option B per bot)

> **Naming:** CLAUDE.md's "Phase 9.5 (cancel + reschedule, and four-digit booking
> references)" section predates this file and never had a plan of its own. This file is the
> WhatsApp 9.5. When CLAUDE.md is next updated, relabel that section (e.g. "9.5a") so the two
> stop sharing a number.
>
> **Builds on the uncommitted Harbor View work** (`handoff_guard`, Slack/ntfy alerts,
> `warmup`, `tool_activity`, the public voice link). Commit that first (Step 0) so this
> phase's diff is reviewable on its own.

---

## Context

Every bot answers on the web widget and by voice. Neither is where this product's customers
actually live: in Pakistan, and in most of the markets the hotel and trades bots target,
the default way to contact a business is WhatsApp. This phase puts any bot on a WhatsApp
number.

The transport was researched before this plan was written (2 Oct 2026). The conclusion
decides most of what follows:

- **Unofficial gateways are rejected.** OpenWA, WAHA, Evolution API and Baileys all
  impersonate WhatsApp Web on a linked phone. OpenWA's own README says the ban risk is
  "always non-zero", tells you never to connect a primary business number, and calls itself
  "not approved" for anything commercial. A banned number takes a client's business line
  down for weeks. That fits a throwaway demo, not a receptionist.
- **Meta's official WhatsApp Cloud API is the transport,** called directly, with no BSP and
  no Twilio. On the official API, ban risk comes only from behaviour (unsolicited outbound
  messages, block and report rates). An inbound-only receptionist is the lowest-risk
  workload there is.
- **AI receptionists are explicitly allowed.** Meta's 15 Jan 2026 terms ban
  *general-purpose* AI assistants from the Business Platform. A bot a business runs for its
  own customers is fine. The policy also requires automation to offer "prompt, clear, and
  direct escalation paths", which `escalate` and `handoff_guard` already provide.

**Outcome:** any bot, existing or new, can be given a WhatsApp number and answers on it with
the same brain, tools, flows, buttons and bookings it uses on the widget. Every bot starts
on **Option A** (the number lives in *our* Meta business portfolio) and can be moved to
**Option B** (the number lives in the *client's* portfolio, connected to our app through
Embedded Signup) at any time, one bot at a time, as a change to that bot's data, not a code
change or a redeploy.

### Decisions taken (from clarification)

| | |
|---|---|
| Transport | **Meta WhatsApp Cloud API, direct.** No BSP, no Twilio; `twilio_whatsapp_from` is removed. |
| Hosting, now | **Option A** for every bot: numbers registered in our own business portfolio, one admin system-user token. |
| Hosting, later | **Option B per bot, at any time:** the client's own portfolio via Embedded Signup v4, optionally with coexistence (their WhatsApp Business app stays live on the same number). Built in this phase behind a flag and live-verified once Tech Provider approval lands. |
| Scope of the fleet | **Every present bot and every future one.** `whatsapp` is a config section every `TenantConfig` inherits (default off). A mixed fleet, some bots on A and some on B, is the normal state; no global flag ever moves a bot. |
| Direction | **Inbound conversations only.** The bot replies inside the 24-hour customer service window. No template messages, reminders or campaigns. |

### What this deliberately does *not* do

- **No outbound messages started by the business.** Reminders, re-engagement and marketing
  all need pre-approved templates, template management and opt-in records. That's a phase of
  its own, and it's the part of WhatsApp where ban risk actually lives.
- **No Instagram or Messenger.** Same Meta app family, different webhooks and APIs. The
  adapter seams here (`whatsapp_schema.py`, the renderer) are what a later Messenger adapter
  would copy, not share.
- **No "reply as a human" inbox in `/admin`.** On Option A, staff follow up from their own
  phone, using the customer's WhatsApp number that the escalation alert carries. On Option B
  with coexistence, staff reply from the WhatsApp Business app and the bot pauses (Step 10).
  A panel inbox is a separate product.
- **No WhatsApp groups, calling, Flows (Meta's form product) or catalogs.**
- **No draft-preview on WhatsApp.** A WhatsApp number always serves the live config.
  "Preview draft" stays on the widget's Test Agent link.
- **No new brain channel.** See D1. This is the decision most likely to be "simplified" the
  wrong way later.

---

## Done when

1. A WhatsApp message to a bot's number is answered by **that** bot, from its own live
   config, with its buttons rendered as real WhatsApp buttons or lists, and a booking made
   that way produces the same `jobs` row a widget booking does (with `channel = "whatsapp"`).
2. **Two bots on two numbers answer independently,** each with its own prompt, thread and
   token. Proven offline (every outbound request carries the right bot's token and number id)
   and live (the test number on one bot, a real number on another).
3. **Any one bot moves A → B without touching any other bot,** with no code change or
   redeploy: its `whatsapp` section and Vault token change, nothing else does. Proven offline
   end to end against a mocked Graph API, and live once Tech Provider approval exists.
4. A duplicate webhook delivery never produces a duplicate reply; a forged webhook (bad
   signature) is refused; an unknown, archived or disabled bot's number gets no reply and no
   spend.
5. The customer sees "read" and a typing indicator within ~1s of sending; the reply follows
   as **one** WhatsApp message in the normal case.
6. A tap on a flow button runs the flow at **`llm_requests: 0`**, exactly as on the widget.

---

## ⚠️ Blocked on external input — start these on day one

None of these are code, and two of them take days to weeks. Start them in parallel with
Step 1.

| Needed | Why | Who |
|---|---|---|
| A Meta business portfolio + a Meta app (Business type, WhatsApp use case) | Everything | You |
| **The Meta app published (Live mode)** | Found live, 2026-10-03, in the app's own setup page: "Apps will only be able to receive test webhooks sent from the app dashboard while the app is unpublished. No production data, including from app admins, developers or testers, will be delivered unless the app has been published." Publishing needs, in App settings → Basic: a **privacy policy URL**, **user data deletion** info, a **1024×1024 app icon** and a **category**. We can serve `/privacy` and `/data-deletion` ourselves from the Railway domain. Not needed until the first real (non-dashboard) message test, Step 9. | You (+ the two pages, us) |
| A **second** Meta app for development | One app has one webhook callback URL. Pointing the production app at a dev tunnel breaks production. | You |
| **Business verification** (Pakistan: SECP certificate or a sole-proprietor tax registration, NTN, a matching website) | **Not needed to start.** Unverified portfolios get the Cloud API with **2** numbers, and replies to customers who wrote first are uncapped (the 250/24h limit counts only business-initiated sends). Verification raises the cap to **20** and is a prerequisite for Tech Provider (Option B). It needs real documents for a real entity, so do it once one exists. See "Starting without a registered business" below. | You, before a 3rd number or Option B |
| **A dedicated SIM per bot** (not a personal number; no WhatsApp account on it, or delete that account first) | Option A numbers. It must receive the one-time code by SMS or voice, and it must be a number you can **hand to the client** later (Option B, path B2). | You |
| **A page on our website** listing the businesses we operate bots for | Display names must have "a clear relationship with your business's legal name". For an agency the relationship must be "evident and clear in your business website". Option A display names will be `<Bot> by <Company>`. | You |
| Tech Provider approval (business verification → app review with 2 videos → access verification; Infobip quotes ~3–5 business days per review step) | Option B only. Not needed for Option A. | You, after verification |
| Each client's own Facebook login and business portfolio | Option B: **only the business owner can complete Embedded Signup.** We cannot move a bot to B without them. | Each client |

### Starting without a registered business

The business portfolio can be the AI-receptionist product itself: a developer building and
selling software is a legitimate business purpose, pre-revenue or not, as long as every
detail entered is true. Unverified, that portfolio can do everything Steps 0–9 need:

| | Unverified | Verified |
|---|---|---|
| Meta's test number (development) | ✅ no verification, no display name, no payment method | ✅ |
| Real numbers on Cloud API | ✅ up to **2** | up to **20** |
| Replies to customers who wrote first | ✅ uncapped | ✅ uncapped |
| Business-initiated sends (templates; not used in this phase) | 250 unique recipients / 24h | 2,000 → scaling |
| Tech Provider → Option B | ❌ | ✅ |
| Official Business Account (green tick) | ❌ | eligible |

**The catch is display names, not verification.** A real number's display name must match the
portfolio's business and its website. While the portfolio is the product itself:

- **Demo numbers use the product's own brand** (e.g. `<Brand> AI Receptionist`), not a demo
  tenant's name. "Harbor View Suites" is fictional; as a display name it would be rejected,
  and presenting a made-up hotel to the public as real is exactly what the display-name
  rules exist to stop. The bot can still *play* Harbor View in conversation. Its first reply
  should say it's a demo.
- **A real client's name** on a number in our portfolio (`<Client> by <Brand>`) needs the
  client relationship stated on our website. That only becomes true once a client exists.

**Getting verified later** needs official documents in the legal name entered. For a sole
trader, Meta has accepted a personal name as the legal name with the brand as the
"alternative business name" (an Israeli sole-proprietor report, 2026). ⚠️ VERIFY whether
Meta accepts a Pakistani individual NTN / FBR registration as a sole proprietor's business
document, versus needing a registered entity (e.g. an SECP single-member company). Ask an
accountant before choosing; this decides when Option B can start.

---

## Architecture — decisions worth stating first

### D1. WhatsApp is a chat *surface*, not a new brain channel

The tempting design is `stream_turn(channel="whatsapp")`. It is wrong, and the reason is
concrete. The brain branches on `channel == "chat"` in at least six places:

- `native_tools_for` binds `offer_actions` / `offer_cards` / `start_flow` only on chat
  (`app/tools/registry.py:95-141`);
- `${ui_rule}` and the chat length rule apply only on chat (`app/brain/prompts/system.py:198,219`);
- postbacks are honoured only on chat (`app/brain/runner.py:93`);
- the auto-link fallback runs only on chat (`runner.py:261`);
- `tool_activity` is chosen by channel (`app/brain/tool_activity.py:38-40`);
- acknowledgements are keyed `tool.channel` (`app/brain/acknowledge.py:43-59`).

A third value would silently lose buttons, cards, flows and the UI briefing. Worse,
`require_channel_enabled` maps an unknown channel to `None` and **passes**
(`app/tenancy/loader.py:199`), so even the kill switch would fail open.

So the brain channel stays **`"chat"`**: WhatsApp is a text conversation with buttons, which
is exactly what "chat" means to the graph. What differs is the *rendering target*, carried
separately:

- `stream_turn(..., surface="whatsapp")` → `configurable["surface"]`. It is read in exactly
  two places: the prompt (a WhatsApp formatting rule, D6) and `record_channel` (D9).
- Graph nodes never branch on it, so convention #4 holds: nothing vendor-specific in a node.
- `require_channel_enabled` is hardened to **raise on an unknown channel** (Step 1), so the
  next adapter that tries `channel="whatsapp"` fails loudly instead of open.

### D2. Answer fast with a 200, think in the background, serialise per conversation

Meta treats anything other than a prompt 200 as a failed delivery and "retries delivery with
decreasing frequency… for up to 7 days", and its docs warn that retries "can result in
duplicate webhook notifications". So the route:

1. verifies the signature on the raw body,
2. parses, de-duplicates and routes,
3. hands each message to a background conversation runner,
4. returns 200, and never waits on the brain.

The runner keeps **one in-flight turn per conversation** (`(tenant_id, wa_id)`, an
`asyncio.Lock` per key). Messages that arrive mid-turn are buffered and, when the turn ends,
**coalesced into the next turn**. People type "hi" / "i want to book" / "tomorrow" as three
messages; answering each separately costs three billable replies and reads like a bot. This
is the text equivalent of the voice tester's continuation mode, with one difference: there is
no timer, only "is a turn already running". A button tap (postback) is never merged with text
and always runs as its own turn.

The trade-off, stated plainly: **this is at-most-once on a crash.** A 200 followed by the
process dying mid-turn loses that reply, and Meta won't retry. The mitigation is a graceful
drain: `lifespan` shutdown awaits in-flight WhatsApp turns, bounded below Railway's grace
period. The alternative (200 only after the reply is sent) makes every slow turn a retry and
every retry a duplicate. That's worse.

De-duplication has two layers:

- an in-memory TTL set of message ids (`wamid`), which catches Meta's fast retries;
- a unique index on `chat_messages(tenant_id, provider_message_id)` (Step 7), which catches a
  retry that lands after a redeploy.

If the store is down, only the in-memory layer applies; that is logged, not fatal.

### D3. One turn → one WhatsApp message, wherever possible

Two facts make this load-bearing rather than a nicety:

- **Order across sends isn't guaranteed.** Meta: "the order in which messages are delivered
  is not guaranteed to match the order of your API requests". A text sent before its own
  buttons can arrive after them.
- **Every reply is billable past the free tier.** Since **1 Oct 2026** each number gets
  1,000 free service messages a month. "Meta charges as of the 1,001st", with no roll-over.

So the renderer (Step 5) folds a turn's text and artifacts into a single interactive message
whenever Meta's limits allow:

| Turn produced | Sent as |
|---|---|
| text only | `text` (≤4096; split on paragraph boundaries only if longer) |
| text + 1–3 reply/flow/slot buttons | `interactive.button`, text as body (body ≤1024; longer → use a list) |
| text + 4–10 options, or text > 1024 + options | `interactive.list` (body ≤4096, ≤10 rows, row title ≤24, description ≤72, button label ≤20) |
| text + exactly 1 link button, no reply buttons | `interactive.cta_url` (label ≤20) |
| text + several links | links appended to the body as `Label — url` (WhatsApp auto-links them); any reply buttons still use the button/list form |
| cards, 2–10, all with images, uniform buttons | `interactive.carousel` (text as the required body ≤1024; card body ≤160 with ≤2 line breaks; image or video header only; "button types and numbers must match across all cards") |
| 1 card | `interactive.button` with an image header, or `cta_url` if the card is a link |
| cards that can't satisfy carousel rules | `interactive.list` (title + subtitle per row, images dropped). A degraded card beats a refused message. |
| handoff | the destination number appended to the text as a line |
| error | a fixed apology. **Never `str(exc)`**: the chat SSE path sends error text to a browser the operator controls; on WhatsApp it would reach the customer. |

Only when a turn genuinely can't fit (a carousel plus text over 1024) does it send two
messages, sequentially and awaiting each API response. Misordering is then possible but rare,
and is accepted and documented rather than solved with a status-webhook handshake.

**The acknowledgement becomes the typing indicator.** Convention #1 (acknowledge, then act)
exists so a *caller* never sits in silence. On WhatsApp, the read receipt plus typing
indicator (one Graph call, sent before the turn starts) does that job for free. A "let me
check…" message would cost one of the 1,000 free messages and might arrive after the answer.
The brain still emits `acknowledgement`; the WhatsApp adapter drops it.

### D4. Tenant routing is by `phone_number_id`, and ambiguity fails closed

Every inbound payload carries `value.metadata.phone_number_id`. That id, never the display
number, is the routing key, the same way `widget_key` and `vapi.assistant_id` are today.

- `find_by_whatsapp_number_id` joins `find_by_phone` / `find_by_widget_key` /
  `find_by_assistant_id` in both repositories (`app/tenancy/repository.py:85-107`,
  `supabase_repository.py:234-253`).
- **Two bots claiming one number is a cross-tenant leak**, so a lookup that matches more than
  one bot returns nothing and logs at ERROR, and the admin save path 409s on a collision.
- **Clone and template creation strip the `whatsapp` routing ids.** A cloned bot that
  inherited its source's `phone_number_id` would split one number's traffic between two bots.
  This is the same reason clones don't copy widget keys.
- An archived bot, a bot with `whatsapp.enabled = false`, or an unknown number: the route
  returns 200 (a non-200 would buy seven days of retries), sends nothing and logs once.

### D5. A→B is data, and the token rule is the safety property

Per bot, `TenantConfig.whatsapp` holds the routing ids and `hosting: "platform" | "client"`
(Option A | Option B). Credentials:

| hosting | token used for this bot's sends |
|---|---|
| `platform` (A) | per-bot Vault `whatsapp_access_token` if set, else the shared `WHATSAPP_SYSTEM_USER_TOKEN` (our admin system user covers every number in our portfolio) |
| `client` (B) | per-bot Vault `whatsapp_access_token` **only** — the business integration system-user token from that client's Embedded Signup. **No env fallback, ever.** |

The Option B rule is `app/mcp/oauth.py`'s Cal.com rule again, for the same reason. A missing
client token that fell back to our platform token would either fail confusingly or, worse,
send as the wrong business. A Vault *error* is never read as "no secret"
(`resolve_secret`'s existing contract, `app/tenancy/secrets.py:74`).

Because the webhook is one URL for the whole app, an Option B client's number reaches the same
route once its Messaging account subscribes our app (`POST /{waba_id}/subscribed_apps`).
Nothing about routing changes when a bot switches, only which id and which token. The same
Meta app serves both our own numbers (A) and clients' numbers (B). ⚠️ VERIFY in Step 0 that a
Tech-Provider-approved app can keep direct-developer numbers in its own portfolio
(high-confidence, unconfirmed).

### D6. The prompt learns it's on WhatsApp and who it's talking to

Two additions, both rendered by `app/brain/prompts/system.py` from `configurable`, neither
read by a node:

- **`${surface_rule}`** (WhatsApp only): keep replies short; WhatsApp formatting (`*bold*`,
  `_italic_`, `- ` bullets) with no headings, tables or markdown links; up to 3 options show
  as buttons and up to 10 as a pick-list; keep labels under 20 characters. It is
  auto-appended to overrides under `prompt_augmentation: auto_append`, exactly like
  `${ui_rule}`. The renderer *also* converts markdown deterministically (`**x**` → `*x*`,
  `# h` → `*h*`, `[t](u)` → `t — u`), because a pasted prompt will produce markdown anyway.
- **The customer's number.** WhatsApp hands us the customer's phone (`wa_id`) on every
  message, so the bot should never ask for it. `stream_turn(..., caller_number="+<wa_id>")`
  renders "The customer is messaging from +92…; use it as their contact number for bookings
  unless they give another." The `caller` state field (declared since Phase 1, never written)
  stays unwritten. Writing it is `plans/phase10.md` item 10's job, and the prompt line is all
  booking needs.

### D7. Sessions, threads and memory

- **Session = one conversation burst:** `(tenant_id, wa_id)`, ended by `whatsapp.session_idle_hours`
  of silence (default 24, matching the service window). A new session starts a new
  `chat_sessions` row and a new thread (`session_id = f"wa:{chat_session.id}"`, so
  `thread_id = f"{tenant_id}:wa:{id}"`; `runner.py:278-309` builds it).
- **Threads are keyed by tenant, never by `phone_number_id`,** so moving a bot to a new number
  (Option B) doesn't orphan an open conversation.
- The checkpointer's existing 48h prune (`pg_cron`, Phase 4) bounds history. A customer
  returning on day 3 starts fresh, which is the right default for a receptionist.

### D8. All of Meta's wire format lives in one module

`app/channels/whatsapp_schema.py` is to WhatsApp what `vapi_schema.py` is to Vapi: webhook
parsing, message builders, every Meta field limit as a named constant, error-code mapping,
redaction, and **the one function that builds a Graph URL**. That last point matters on a
known schedule. Meta's new account model (rollout began 23 Sep 2026) introduces a WhatsApp
account (WAAC) id. From Meta's "Phase 3" (H1 2028), "all APIs that target a phone number ID
in the endpoint path… must use WAAC IDs instead", and from "Phase 2" (H1 2027)
`messaging_account_id` is required when a token reaches more than one Messaging account on a
number. Storing `whatsapp_account_id` and `messaging_account_id` now, and building paths in
one place, makes both cutovers a single-file edit. The Graph version is a setting (`v26.0`
at writing; ⚠️ pin the current one at build time).

### D9. Records say "whatsapp" even though the brain says "chat"

`book_job` and `escalate` record `Job.channel` / `Escalation.channel` from
`channel_from_config` (`app/tools/context.py:40`). Both columns are unconstrained `text`
(`0001_schema.sql:75,140`), and `daily_job_stats` / `daily_escalation_stats` already group by
channel. A new `record_channel_from_config` returns `surface` when it is `"whatsapp"`, and the
brain channel otherwise. Bookings then show up as WhatsApp in analytics with no view change.
**The escalator choice keeps using the brain channel** (`get_escalator(tenant, "chat")` →
`SmsCallbackEscalator`), so WhatsApp can never be mistaken for a voice call that can warm-transfer.

### D10. Spend and abuse caps ship with the route

A public number billed per message is the same spend hole Phase 9.3 closed for voice. Caps
live in `whatsapp` config with sane defaults, enforced with the existing `ratelimit._hit`
(`app/channels/ratelimit.py`):

- **Per customer:** `max_turns_per_user_per_hour` (30). Beyond that, one fixed "you're
  sending messages quite fast — give me a few minutes" notice, then silence until the window
  resets. One notice per window, never one per message.
- **Per bot:** `max_turns_per_day` (2,000). Beyond that, silence, plus one operator alert
  through the bot's existing `alert_channels`.
- **Stale deliveries:** after an outage, Meta replays up to 7 days of messages. Anything older
  than 23h is dropped (outside the window it would fail as undeliverable anyway). Anything
  older than `stale_after_minutes` (10) is answered with a fixed "Sorry for the slow reply —"
  prefix, so "are you open now?" isn't answered as if it were asked a second ago.

All of this is process-local state, consistent with the single-replica constraint CLAUDE.md
already documents. A second replica would make the caps too permissive, quietly, in the same
way it does for the rate limiter today.

---

## Option A → Option B: how a bot actually moves

Read this before promising a client anything. **We can't move a bot to B on our own:**
Embedded Signup runs under the business owner's own Facebook login and their own business
portfolio. What this phase guarantees is that when a client does it, the switch is one bot's
data and nothing else.

### Once, for the platform

1. Business verification → Tech Provider app review (advanced access to
   `whatsapp_business_messaging` and `whatsapp_business_management`; two screen-recording
   videos: a message sent from our app, a template being created) → access verification.
2. A Facebook Login for Business configuration for **Embedded Signup v4**. v2 and v3 "will be
   deprecated on October 15, 2026", so build nothing on them.
3. Set `WHATSAPP_TECH_PROVIDER=true` and `WHATSAPP_EMBEDDED_SIGNUP_CONFIG_ID`. The admin
   panel's "Move to the client's own WhatsApp account" button appears.

### Per bot, at any time

1. The operator clicks the button and the panel mints a **signed, short-lived onboarding link**
   (`/whatsapp/connect/{token}`, the same signing scheme as test links). The token is in the
   path, so it joins `_CREDENTIAL_PREFIXES` in `app/middleware.py` (CLAUDE.md's `/test/`
   access-log leak, avoided up front).
2. The client opens it, signs in to Facebook, and completes Embedded Signup with either:
   - **B1: a new number**, or their **existing WhatsApp Business app number with coexistence**
     (`featureType: "whatsapp_business_app_onboarding"`); or
   - **B2: the SIM we've been running the bot on**, handed to them. We first deregister it
     from our app (`POST /{phone_number_id}/deregister`) and delete it from our Messaging
     account, then they register it in their portfolio with the one-time code. ⚠️ VERIFY in
     Step 10: whether the display name, quality rating and any downtime survive the move.
     Under Meta's new account model "migrating a business phone number from one Solution
     Partner to another is not supported" (sharing replaces it), but that concerns partners
     sharing a client-owned number, not our own portfolio releasing one. Treat this path as
     unproven until done once.
3. The page posts the returned `code`, `waba_id` and `phone_number_id` to
   `/whatsapp/connect/{token}/complete`. The server:
   - exchanges the code (`GET /oauth/access_token?client_id&client_secret&code`) for a
     business token → Vault `whatsapp_access_token`;
   - calls `POST /{waba_id}/subscribed_apps`;
   - calls `POST /{phone_number_id}/register` (**skipped for coexistence**: "the number is
     already registered");
   - **for coexistence, starts both `smb_app_data` syncs immediately**, because "you have 24
     hours to synchronize… otherwise they must be offboarded and complete the flow again". We
     start the sync to satisfy that rule and **discard** the `history` payloads rather than
     importing them into transcripts (retention, PII);
   - writes `hosting: "client"` and the new ids, keeping `enabled` as it was.
4. The client adds a payment method in WhatsApp Manager (we show the help link). Their card
   pays their messages from then on; ours stops.
5. **If the bot was live on an Option A number (path B1 only):**
   `whatsapp.previous_phone_number_ids` keeps routing the old number to the bot for a grace
   period, with a fixed, model-free reply: "We've moved to +92… — please message us there."
   We can't announce the move proactively, because that would be a business-initiated message
   needing a template. Retire the old number when the grace period ends.

### Back from B (the client leaves, or Meta disconnects them)

An `account_update` webhook with `PARTNER_REMOVED` (reasons include `PRIMARY_INACTIVITY`:
coexistence numbers are disconnected if the phone app isn't opened for ~14 days) sets
`whatsapp.enabled = false`, records the reason for the status route, and alerts the operator.
**It never falls back to the platform token** (D5). Re-onboarding is the same per-bot flow.

---

## Steps

### Step 0 — Meta setup and real payload capture *(live, mostly no code; do first)*

1. Commit the uncommitted Harbor View work as its own commit(s).
2. Create the dev Meta app, its test number and an admin system user. Generate a system-user
   token with both WhatsApp permissions. ⚠️ VERIFY and record the test number's limits (how
   many allow-listed recipients; Meta's page confirms only "relaxed messaging limits" and no
   payment method needed).
3. Point the dev app's webhook at a tunnel to the dev box running Step 3's route in a
   capture-only mode. Send the test number:
   - a text;
   - a reply-button tap;
   - a list selection;
   - an image with a caption;
   - a voice note;
   - a location;
   - a reaction.

   Collect the `sent` / `delivered` / `read` / `failed` statuses. Commit the payloads,
   **redacted** (numbers replaced, names removed), as `tests/fixtures/whatsapp/*.json`. Every
   parser test runs against what Meta really sends, not what its docs show. Phase 9 Part A
   learned this the hard way with Cal.com's MCP schemas.
4. Close the ⚠️ VERIFY items that need a live account:
   - the reply-button body limit;
   - whether interactive carousel image headers accept `link`, or need an uploaded media `id`;
   - the maximum quick replies per carousel card;
   - whether a `cta_url` may carry `tel:`;
   - the typing indicator's lifetime;
   - whether read receipts / typing indicators count as billable messages (believed not);
   - the per-recipient pair rate limit;
   - the error codes for "outside window" (believed 131047), "pair rate limit" (believed
     131056) and "token invalid" (190).
5. Start the website "businesses we operate for" page. Start business verification as soon as
   a real entity exists to verify; until then the phase proceeds unverified (see "Starting
   without a registered business").

### Step 1 — Config, settings, routing lookup

- **`TenantConfig.whatsapp: WhatsAppSettings`** (`app/tenancy/models.py`). It lives in the
  JSONB, outside `_TENANT_COLUMNS` (`app/tenancy/sync.py:31-40`), so no migration is needed.
  Every existing bot inherits the defaults with no edit.
  ```python
  class WhatsAppSettings(BaseModel):
      enabled: bool = False
      hosting: Literal["platform", "client"] = "platform"   # Option A / Option B
      phone_number_id: str | None = None        # the routing key (D4)
      display_phone_number: str | None = None   # display + wa.me link only; never routed on
      messaging_account_id: str | None = None   # == WABA id (renamed by Meta, Sep 2026)
      whatsapp_account_id: str | None = None    # WAAC id: unavailable until Meta Phase 2 (H1 2027)
      previous_phone_number_ids: list[str] = []  # A→B grace-period forwarding (B1)
      coexistence: bool = False                  # B only: client's Business app shares the number
      human_pause_minutes: int = Field(30, ge=1, le=1440)
      session_idle_hours: int = Field(24, ge=1, le=168)
      max_turns_per_user_per_hour: int = Field(30, ge=1)
      max_turns_per_day: int = Field(2000, ge=1)
      stale_after_minutes: int = Field(10, ge=1)
      list_button_label: str = Field("Options", max_length=20)
  ```
  Validators:
  - `enabled` requires `phone_number_id`;
  - `coexistence` requires `hosting == "client"`;
  - every id is digits only.
- `OPERATOR_ONLY_PATHS` (`app/tenancy/admin.py:80-91`) gains `whatsapp.hosting`,
  `whatsapp.phone_number_id`, `whatsapp.messaging_account_id`, `whatsapp.whatsapp_account_id`
  and `whatsapp.previous_phone_number_ids`.
- `find_by_whatsapp_number_id` on both repositories. It matches `phone_number_id` **and**
  `previous_phone_number_ids` (the latter returned as "moved", not as a live route), and fails
  closed on ambiguity (D4).
- The admin save path refuses a `phone_number_id` already held by another bot (409). Clone and
  create-from-template reset `whatsapp` to defaults.
- `require_channel_enabled` raises `ValueError` on an unknown channel (D1).
- **Settings** (`app/config.py`), a `whatsapp_*` group matching the `twilio_*` / `voice_*`
  convention:
  - `whatsapp_enabled` (False; the route 404s when off, like `ADMIN_ENABLED`);
  - `whatsapp_app_id`;
  - `whatsapp_app_secret` (signatures and code exchange);
  - `whatsapp_verify_token`;
  - `whatsapp_system_user_token` (Option A shared);
  - `whatsapp_graph_api_base` (`https://graph.facebook.com`);
  - `whatsapp_graph_version`;
  - `whatsapp_timeout_seconds`;
  - `whatsapp_tech_provider` (False);
  - `whatsapp_embedded_signup_config_id`;
  - `whatsapp_shutdown_drain_seconds`.

  **Remove `twilio_whatsapp_from`** and its `.env.example` line: it's read nowhere and points
  at a transport this plan rejected.
- **Preflight** (`app/preflight.py`): under `APP_ENV=production` with `WHATSAPP_ENABLED=true`,
  require `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN`. A webhook without signature
  verification accepts forged messages that spend money and can book jobs, so it **fails
  closed**, unlike the fail-open dev conventions. `/health` `problems[]` reports an enabled
  platform bot with no resolvable token.
- `app/channels/whatsapp_tokens.py::token_for(tenant)` implements D5's table.

### Step 2 — Wire format and Graph client

- **`app/channels/whatsapp_schema.py`** (D8): an inbound `parse_webhook(payload)` →
  `[InboundMessage | StatusUpdate | AccountEvent | EchoMessage]`.

  Inbound message types and how they map:

  | type | becomes |
  |---|---|
  | `text` | its text |
  | `interactive.button_reply` / `list_reply` | the id decoded per Step 5 |
  | `button` (template quick reply) | its payload |
  | `audio` | Step 11, otherwise a fixed "please type" reply |
  | `image` / `video` / `document` with caption | the caption, plus "(sent a photo)" |
  | `location` | "Shared a location: <name>, <address> (<lat>, <lng>)" |
  | `reaction` | ignored |
  | anything else | one fixed "I can only read text and voice notes here" reply |

  It also carries:
  - builders for every row of D3's table;
  - each Meta limit as a named constant;
  - `graph_url(target_id, edge)`;
  - error-code classification;
  - **`redacted(payload)`**, which strips message bodies, names and every phone number. Never
    log a raw WhatsApp payload: it is customer PII end to end, the WhatsApp cousin of the Vapi
    Twilio-credentials gotcha.
- **`app/channels/whatsapp_api.py`**: `send(tenant, message)`, `mark_read_typing(tenant,
  wamid)`, `download_media(tenant, media_id)` (`GET /{media_id}` → url → `GET url` with the
  bearer; ⚠️ VERIFY the url lifetime), `number_info(tenant)` and `subscribed_apps(tenant)`.
  Built on `shared_async_client` (`app/tools/http_client.py:18`) with **the token fingerprint
  in the cache key**, so two bots' tokens never share a client. Errors map to a
  `WhatsAppSendError(code, retryable)`, logged with `type(exc).__name__` (CLAUDE.md: an httpx
  timeout's `str()` is empty).

### Step 3 — The webhook route

`app/channels/whatsapp.py`, included in `app/main.py` alongside the other channel routers and
**before** the `/admin` mount and SPA catch-all (`main.py:680-699`, pinned by
`tests/test_api.py:350`).

- `GET /whatsapp/webhook`: `hub.mode == "subscribe"` and `hub.verify_token` compared with
  `hmac.compare_digest` → return `hub.challenge` as plain text; otherwise 403.
- `POST /whatsapp/webhook`:
  1. Read the raw body, capped at 3 MB (Meta's stated maximum).
  2. Verify `X-Hub-Signature-256` = HMAC-SHA256(app secret, raw body) with `compare_digest`,
     **before** any JSON parsing. A bad or missing signature → 401.
  3. Parse, then route each change:
     - `messages` → de-duplicate (D2) → resolve the bot (D4) → enabled? → cap check (D10) →
       hand to the runner;
     - `statuses` → `failed` logged at WARNING with its code, otherwise counted at DEBUG;
     - `account_update` → the "back from B" handling;
     - `smb_message_echoes` → the human pause (Step 10);
     - `history` → counted and dropped.
  4. 200 for every correctly signed request, whatever happened inside.
- Both routes 404 when `WHATSAPP_ENABLED=false`.

### Step 4 — The conversation runner

`app/channels/whatsapp_turns.py` implements D2 and D7. For each runnable message:

1. `mark_read_typing`.
2. Find or open the session (memory first; cold path: latest `chat_sessions` row for
   `(tenant, 'whatsapp', wa_id)` plus its last message time).
3. Record the user message with its `provider_message_id`. A unique violation means
   "duplicate": stop.
4. Call `stream_turn(text=…, tenant_id=…, session_id=f"wa:{session.id}", channel="chat",
   surface="whatsapp", caller_number="+"+wa_id, postback=…)`.
5. Collect `token` text (ignore `acknowledgement` and `tool_*`) and the last
   `actions` / `cards` / `suggestions` / `handoff` artifacts.
6. Render (Step 5), send, and record the assistant message.

Two behaviours to get exactly right:

- **Overall turn timeout** (60s) → the fixed apology.
- **Coalescing:** buffered plain texts are joined with newlines into one turn; postbacks run
  alone, in arrival order.

`lifespan` gains the drain (`await` in-flight tasks up to `whatsapp_shutdown_drain_seconds`)
beside `close_shared_clients()`, and calls `schedule_warmup` at boot for every enabled bot.
WhatsApp has no handshake to warm on, and warm-up measured ~8s cold on harbor-view-suites.

### Step 5 — The renderer

`app/channels/whatsapp_render.py`: `render_turn(text, artifacts, tenant) -> list[OutboundMessage]`.
It is a **pure function**, the most heavily unit-tested file in the phase, implementing D3's
table plus:

- **Button ids** (≤256 chars). A flow button → `f:<flow_id>`, and a tap becomes
  `postback="flow:<id>"` with the label as text. Every other reply button → `r:<value or
  label>`, and a tap becomes that text, exactly what the widget sends
  (`widget/src/ActionButtons.tsx:53-60`). Stateless on purpose: no server-side map to lose on
  a restart.
- **Labels:** buttons truncate to 20 characters and list rows to 24, with an ellipsis; the
  full label goes into the row description (72).
- **Slots** (`kind: "slots"`) render as buttons or list rows whose reply is the slot label,
  matching the widget's chips.
- **Markdown → WhatsApp** conversion (D6).
- **Over-limit counts** (>10 options) keep the first 10 and log a WARNING naming the bot.

### Step 6 — Brain plumbing (small, and the only brain edits)

- `stream_turn` gains `surface: Literal["widget","whatsapp"] = "widget"` and
  `caller_number: str | None = None`, both into `configurable` (`runner.py:40-52,278-309`).
- `app/brain/prompts/system.py`: `${surface_rule}` and the caller line (D6). Both are absent
  for `surface == "widget"` and on voice.
- `app/tools/context.py::record_channel_from_config` (D9), used by `book_job`
  (`booking_tools.py:232,264`) and `escalate` (`messaging_tools.py:104-115`) for the
  *recorded* channel only.
- Postbacks need nothing: `channel == "chat"` already enables them (`runner.py:93`).

### Step 7 — Persistence

`app/db/migrations/0013_whatsapp.sql`:

```sql
alter table chat_sessions
  add column surface text not null default 'widget'
    check (surface in ('widget', 'whatsapp')),
  add column external_user_id text;          -- wa_id (customer phone digits)
create index chat_sessions_surface_user
  on chat_sessions (tenant_id, surface, external_user_id, started_at desc);
alter table chat_messages add column provider_message_id text;
create unique index chat_messages_provider_message
  on chat_messages (tenant_id, provider_message_id)
  where provider_message_id is not null;
```

- RLS is unchanged: both tables are already tenant-scoped and `FORCE`d. The existing 30-day
  `pg_cron` prune covers the new PII column.
- **No view changes.** `daily_chat_stats` won't split by surface in this phase, and every new
  view would need `security_invoker` (CLAUDE.md's 0008 gotcha). Splitting is an easy follow-up.
- `ChatSession` gains `surface` and `external_user_id`; `ChatMessage` gains
  `provider_message_id` (`app/db/models.py:95-122`). `ChatLog` gains
  `find_latest_chat_session(tenant_id, surface, external_user_id)`, in `SupabaseStore` and
  `InMemoryStore` both. The InMemory version must enforce the same unique constraint, or the
  dedupe test proves nothing.
- `_PURGE_TABLES` needs no change (same tables). `purge_tenant` already deletes the bot's
  Vault secrets; for an Option B bot it also makes a best-effort
  `DELETE /{waba_id}/subscribed_apps`.
- The `/admin/api/tenants/{id}/chats` list shows a surface badge.

### Step 8 — Admin panel

- **`GET /admin/api/tenants/{id}/whatsapp`**: a computed status, never a stored flag (the
  Phase 9.4 D1 lesson). It reports:
  - hosting;
  - whether a token resolves;
  - `number_info` (display number, verified name, quality rating, name/verification status,
    platform type, throughput — ⚠️ VERIFY field names in Step 0);
  - whether our app id is in `subscribed_apps`;
  - **the token's expiry**, via `GET /debug_token` authenticated as the app
    (`APP_ID|APP_SECRET`), shown as a date and **flagged as a problem inside 14 days**. The
    production system-user token is a 60-day one by the operator's choice (expires
    2026-12-02), and an expired token fails every send with OAuth error 190 and nothing
    else visible;
  - the last `account_update` reason, if any;
  - `connected: bool` plus a human-readable reason when it isn't.
- **`WhatsAppSection`** in `admin/src/views/Config.tsx`, beside `ChannelsSection` (:1807):
  - the enabled checkbox and the caps;
  - a read-only status card with an "Option A — our number" / "Option B — client's account"
    badge;
  - operator-only id fields;
  - the "Move to the client's own WhatsApp account" button (visible only when
    `whatsapp_tech_provider` is on; otherwise a one-line note saying B needs Tech Provider
    approval).
- **`DeployDialog.tsx`**: the `whatsapp` publish target (:22, currently "Needs a Twilio
  WhatsApp sender.") reflects the real status. The share block gains `https://wa.me/<digits>`,
  which is public by construction (it's a phone number).
- `admin/src/api.ts`: new types, written to match the routes' actual response shapes.
  CLAUDE.md's `createTenant` gotcha: an inaccurate annotation turns off the only guard
  (`tsc --noEmit`) on this wire contract. Rebuild `admin/dist`.

### Step 9 — Option A binding script, then live on two bots

`scripts/connect_whatsapp.py --tenant <id> --phone-number-id <id> [--register --pin ######]
[--token …] [--dry-run]`:

1. Validates the number via `number_info` and fills `display_phone_number` /
   `messaging_account_id`.
2. Registers it if needed. Meta is deprecating the PIN for eligible numbers but says to
   "continue sending a valid 6-digit pin".
3. Ensures `subscribed_apps` on our Messaging account (idempotent).
4. Runs the collision check.
5. Writes the bot's config **through the admin save + deploy path**, never `sync_tenants`
   (which refuses against `TENANT_SOURCE=supabase` without `--force`: the stomp). A per-bot
   `--token` goes to Vault via `set_tenant_secret`.

Operator runbook, per number (into `content/README.md` § "Connecting WhatsApp"):

1. WhatsApp Manager → our Messaging account → Add phone number.
2. Set the display name to `<Bot> by <Company>`.
3. Verify the one-time code.
4. Run `connect_whatsapp`.
5. Turn on `whatsapp.enabled` in `/admin` → Deploy.

**Live (dev app):**
- the test number on `harbor-view-suites`;
- then a real SIM on `hotel-mzv`, which also exercises the 2-number cap before verification.

### Step 10 — Option B, code-complete behind `WHATSAPP_TECH_PROVIDER`

- `/whatsapp/connect/{token}`: a server-rendered page, like `/bot/{key}`. It loads Meta's
  JavaScript SDK from `connect.facebook.net` (the one external script, page-scoped) and runs
  Embedded Signup v4 with the session-logging listener, using the coexistence feature type
  when the operator chose coexistence.
- `/whatsapp/connect/{token}/complete`: the server half of the per-bot flow above (exchange →
  Vault → subscribe → register or sync → config).
- **The human pause (coexistence only):**
  - `smb_message_echoes` (staff replied from the app) → `paused_until[(tenant, wa_id)] =
    now + human_pause_minutes`. During a pause, inbound messages are recorded and get no bot
    reply. A staff message of exactly `#bot` ends the pause early.
  - The pause is in memory, so a restart may resume the bot early. That's documented and
    acceptable at one replica.
- `previous_phone_number_ids` forwarding replies.
- `PARTNER_REMOVED` handling.
- **Offline-tested against a mocked Graph API end to end**, including the "no env fallback for
  `client` hosting" property. **Live-gated:** stays unverified until Tech Provider approval and
  a willing pilot client exist. Record it as such in CLAUDE.md, like Part C's crawl.

### Step 11 — Voice notes *(optional; ship Steps 1–10 without it)*

`audio` → `download_media` → Deepgram's pre-recorded endpoint (reusing the 9.3 Deepgram key;
a new `transcribe_file(bytes, mimetype)` beside the streaming adapter in `app/voice/stt/`) →
the transcript runs as a text turn, and the reply is text, not speech. Cap duration and size.
⚠️ VERIFY Deepgram's handling of Urdu and mixed Urdu/English before promising it to a
Pakistani client. Without a key, audio gets the fixed "please type" reply.

### Step 12 — Deploy and live verification

1. Railway variables (`WHATSAPP_*`).
2. Production Meta app webhook → `https://ai-receptionist-production-5cb4.up.railway.app/whatsapp/webhook`.
3. Apply `0013`.
4. Bind production numbers with `connect_whatsapp`.
5. Run the checklist below.

### Files this phase adds

`app/channels/whatsapp.py`, `whatsapp_schema.py`, `whatsapp_api.py`, `whatsapp_turns.py`,
`whatsapp_render.py`, `whatsapp_tokens.py`, `whatsapp_connect.py` (Step 10);
`app/db/migrations/0013_whatsapp.sql`; `scripts/connect_whatsapp.py`;
`tests/fixtures/whatsapp/*.json`; `tests/test_whatsapp_*.py`. **Edited:** `models.py`,
`config.py`, `preflight.py`, `loader.py`, both repositories, `admin.py` (tenancy + channels),
`runner.py`, `prompts/system.py`, `tools/context.py`, `booking_tools.py`,
`messaging_tools.py`, `db/models.py`, `db/store.py`, both stores, `main.py`, `middleware.py`,
`Config.tsx`, `DeployDialog.tsx`, `api.ts`, `.env.example`.

---

## Testing

All offline, with no Meta account, using the Step 0 fixtures:

- **Webhook auth:**
  - verify-token GET succeeds with the right token and gets 403 with the wrong one;
  - a valid signature → 200; one flipped body byte → 401; a missing header → 401;
  - `WHATSAPP_ENABLED=false` → 404 on both routes.
- **Routing, fails closed:**
  - an unknown number, an archived bot, or `enabled=false` → 200 and **zero** outbound
    requests (assert on `mock_http`'s captured list);
  - two bots claiming one number → no route, plus an ERROR log;
  - the admin save path 409s on the collision;
  - a clone has no `whatsapp` ids.
- **Isolation, the load-bearing one:** two bots, two numbers, interleaved messages. Every
  outbound request carries **its own bot's** `Authorization` and `/{phone_number_id}/`
  path; `scripted`'s `seen_prompts` show each bot's own prompt; thread ids differ.
- **The Option B token rule:** a `client` bot with no Vault token sends nothing and logs
  loudly, while `WHATSAPP_SYSTEM_USER_TOKEN` is set. Verify the test fails if
  `token_for` is changed to fall back.
- **De-duplication:** the same `wamid` twice → one turn. A retry after
  `reset`-simulating-restart is caught by the store's unique index.
- **The brain-channel guard (D1):** a WhatsApp turn's `bound_tool_names` include
  `offer_actions` / `offer_cards` (they would vanish under `channel="whatsapp"`), and
  `require_channel_enabled(…, "whatsapp")` raises.
- **Runner:**
  - three rapid texts → **one** turn whose input contains all three;
  - a postback is never merged;
  - the typing indicator goes out before the turn;
  - an `acknowledgement` is never sent;
  - an `error` event sends the fixed apology, never the exception text;
  - the timeout path.
- **Flows:** a flow-button tap → `postback="flow:<id>"` → `llm_requests: 0` (a `scripted`
  model with zero turns, which fails if called).
- **Records (D9):** a booking from WhatsApp → `Job.channel == "whatsapp"` and the phone
  comes from `caller_number`; the escalator chosen is `SmsCallbackEscalator`.
- **Prompt:** `${surface_rule}` and the caller line appear for WhatsApp turns, and are absent
  for widget and voice turns.
- **Renderer:** a table-driven test over every row of D3, including:
  - every truncation boundary;
  - carousel normalisation (mixed button types and a missing image → list);
  - 4096 splitting;
  - markdown conversion;
  - button-id encode/decode round trips.
- **Caps:** the per-user cap sends one notice, then silence; a stale (>23h) delivery is
  dropped; a >10-minute-old delivery gets the apology prefix.
- **Option B (mocked Graph):**
  - the full connect flow;
  - coexistence starts both syncs;
  - an echo pauses the bot and `#bot` resumes it;
  - `PARTNER_REMOVED` disables the bot and alerts.
- **Migration lint** (`tests/test_migrations.py`) passes on `0013`; the route-order test still
  passes; `npm --prefix admin run build` (tsc) is green.
- **Mirror:** `tests/test_chat_channel.py::test_widget_token_drives_the_turn` for driving a
  turn end to end, `tests/test_twilio_notifier.py::test_sends_form_encoded_body_with_basic_auth`
  for asserting on outbound HTTP, and `tests/test_chat_transcripts.py` for persistence.

## Verification (live)

- [ ] Test number → `harbor-view-suites`: a text gets "read" and a typing indicator, then one reply.
- [ ] A reply-button tap and a list selection both work; a flow button shows `llm_requests: 0` in the logs.
- [ ] A carousel renders on Android **and** iOS. They draw interactive messages differently.
- [ ] A booking through WhatsApp lands in Cal.com and in `jobs` with `channel = whatsapp`, and the bot never asked for a phone number.
- [ ] "Speak to a manager" → `escalate` → Slack/ntfy alert carrying the customer's WhatsApp number.
- [ ] A real SIM → `hotel-mzv` answers as hotel-mzv while the test number keeps answering as harbor-view. Cross-check both transcripts in `/admin`.
- [ ] Three rapid messages → one reply.
- [ ] Redeploy mid-conversation: the drain completes the in-flight turn; nothing is answered twice.
- [ ] A forged POST (curl, wrong signature) → 401, nothing sent.
- [ ] `/admin` status card: quality rating and tier are shown and match WhatsApp Manager.
- [ ] Status webhooks: `pricing.billable` flips to `true` on the 1,001st service message of a month (watch it, don't force it).
- [ ] *(Option B, when approved)* One pilot client: Embedded Signup → the bot answers on their number → our token isn't used → `PARTNER_REMOVED` on disconnect disables cleanly.

---

## Cost

- **Meta charges per delivered message** (per-message pricing since 1 Jul 2025). Service
  replies were free until **30 Sep 2026**. From **1 Oct 2026** each number gets 1,000 free a
  month, then every reply is billed. We send no templates, so service messages are the whole
  bill. A booking conversation is roughly 5–8 bot messages, so ~125–200 conversations a month
  per number are free; beyond that, see Meta's rate card for Pakistan (⚠️ look up before
  quoting a client). D3 (one message per turn) and D2 (coalescing) are the cost controls that
  matter. D10 is the abuse control.
- **Who pays:** Option A, our card on our Messaging account, every bot. Option B, the
  client's card, from the moment they add it. This is a commercial reason to move paying
  clients to B, independent of the display-name reason.
- No BSP markup (we're direct). There is a Meta-side throughput cap of 80 msg/s per number
  (20 under coexistence), irrelevant at receptionist volume.

## Risks

1. **Display name rejected under Option A.** Mitigation: the `<Bot> by <Company>` pattern
   plus the website page. If Meta still refuses, that bot needs Option B sooner.
2. **Business verification stalls** (Pakistan documents), or there's no registered entity
   yet. That caps us at 2 numbers and blocks B, but blocks nothing in Steps 0–9. Never
   submit documents for a business that doesn't exist: a rejected or fraudulent
   verification can restrict the whole portfolio and every number in it.
3. **Tech Provider review rejects or drags.** B stays code-complete and unverified; A is
   unaffected.
4. **Meta's account-model rollout is happening right now** (23 Sep → mid-Oct 2026), with
   API changes scheduled for H1 2027 and H1 2028. Contained by D8; re-read
   `account-model-evolution` before each phase of it.
5. **Out-of-order delivery** when a turn needs two messages. Rare by D3; accepted.
6. **At-most-once on a crash** (D2). Mitigated by the drain; accepted.
7. **Process-local state** (locks, dedupe set, caps, human pause) assumes one replica,
   consistent with the existing constraint; a second replica is silently too permissive.
8. **A bot drifting into a "general-purpose assistant"** (an operator pastes a ChatGPT-style
   prompt) is a Meta policy violation on the *number*. Content guidance goes in the runbook;
   enforcement is a human review, not code.
9. **PII.** Customer phone numbers are in every payload. `redacted()` is the only way a
   payload reaches a log line, and the 30-day prune covers the new column.
10. **B2 (handing over our SIM) is unproven.** Prefer B1 (client's own or coexistence number)
    until B2 has been done once live.

## Docs to update when it's done

- `CLAUDE.md`: current state, the D1 / D2 / D3 / D5 gotchas, and the 9.5 numbering clash.
- `AI-Receptionist-Build-Plan.md` §8: an amendment saying WhatsApp is the Meta Cloud API
  through a webhook, not Twilio and not `/chat`.
- `plans/phase10.md` item 4: point here.
- `content/README.md`: "Connecting WhatsApp" (Option A runbook; the Option B per-bot flow).
- `infra/README.md`: the new env vars.
- `.env.example`: add `WHATSAPP_*`, remove `TWILIO_WHATSAPP_FROM`.
- `admin/README.md`, if the section warrants it.

## Sources (read 2 Oct 2026)

- Meta: [pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing) · [webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview) · [create a webhook endpoint](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint/) · [service messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages) · [reply buttons](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-reply-buttons-messages) · [lists](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-list-messages) · [CTA URL](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-cta-url-messages) · [media carousel](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/interactive-media-carousel-messages/) · [typing indicators](https://developers.facebook.com/documentation/business-messaging/whatsapp/typing-indicators) · [access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens) · [phone numbers](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/phone-numbers) · [account model evolution](https://developers.facebook.com/documentation/business-messaging/whatsapp/account-model-evolution) · [Tech Provider](https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/get-started-for-tech-providers) · [onboarding as a Tech Provider](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-customers-as-a-tech-provider) · [coexistence](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users) · [display names](https://www.facebook.com/business/help/757569725593362) · [Business Messaging Policy](https://business.whatsapp.com/policy)
- [TechCrunch on the general-purpose-chatbot ban](https://techcrunch.com/2025/10/18/whatssapp-changes-its-terms-to-bar-general-purpose-chatbots-from-its-platform/) · [OpenWA README](https://github.com/rmyndharis/OpenWA)

---

## Implementation record

### Step 0, item 1 — done (2026-10-03)

The Harbor View work was committed on its own (`f6967ac`, branch `phase-9.5-whatsapp`),
1222 tests green, before any WhatsApp code. Items 2–5 (Meta apps, payload capture, the live
⚠️ VERIFY list) need the Meta account and are still open.

### Step 1 — done, offline-tested (2026-10-03; 1262 tests, ruff clean)

As planned, with one deliberate deviation:

- **The lookup is `resolve_whatsapp_number` in `app/tenancy/loader.py`, not a new
  `find_by_*` method on each repository.** Five test doubles implement the
  `TenantRepository` protocol (`conftest.py`'s `_OverrideRepository` among them); a new
  protocol method would have broken all five for no gain. The resolver is built on the
  protocol's own `list_ids()`/`get()`, so every repository, real or fake, supports it
  unchanged. It returns a `WhatsAppRoute(tenant, kind="live"|"moved")` and raises the existing
  `TenantNotFoundError` family (`TenantArchivedError`, `ChannelDisabledError` for
  `whatsapp.enabled = false`), so the Step 3 route needs one `except`.

What landed:

- **The `TenantConfig.whatsapp: WhatsAppSettings` section**, with validators for:
  - `enabled` requires a number;
  - coexistence requires `client` hosting;
  - digits-only ids;
  - the live number can't also be a previous one;
  - the 20-character list label.

  Every committed bot loads with it off (tested across all of `content/tenants/`).
- **The resolver fails closed.** Two live owners, or two forwarders with no live owner, means
  the number is refused with an ERROR log. When one bot has a number live and another still
  forwards it as retired, the live owner wins.
- **`require_channel_enabled` raises on an unknown channel** (D1).
- **Admin write path:**
  - six `whatsapp.*` paths join `OPERATOR_ONLY_PATHS`;
  - `whatsapp_number_owner` and `WhatsAppNumberConflictError` are checked in `save_tenant`
    (the live chokepoint) and `save_draft` (early feedback). The conflict maps to a 409 on
    PUT, deploy and version switch, and is proven end to end through the real `save_draft`
    with no Supabase write attempted;
  - **every created bot (blank, template or clone) starts with `whatsapp` reset to defaults.**
- **Settings, preflight and `/health`:**
  - the `whatsapp_*` settings group is in `app/config.py` and `.env.example`;
    `twilio_whatsapp_from` is removed;
  - production preflight refuses `WHATSAPP_ENABLED=true` without `WHATSAPP_APP_SECRET` /
    `WHATSAPP_VERIFY_TOKEN`, and refuses Tech Provider mode without the Embedded Signup config
    id;
  - `/health` gains `whatsapp: off|ready|misconfigured` from config alone. Per-bot token checks
    need Vault I/O, so they belong to the Step 8 status route, not a health probe.
- **`app/channels/whatsapp_tokens.py::token_for`** implements D5. **Mutation-checked:**
  re-adding the shared fallback for a `client`-hosted bot makes
  `test_a_client_bot_with_no_token_never_falls_back_to_ours` fail, and restoring it makes it
  pass. A Vault outage propagates for both hosting modes and is never read as "absent".

Tests: `tests/test_whatsapp_config.py` (40).

### Step 0 — partly done, live (2026-10-03)

The account is a reused portfolio ("Muhammad Zain Vazir", unverified, payment method on
file). Its WhatsApp account is `DistroAgent_Zong` (`27322726900720844`, `APPROVED`), and the
number is **+92 310 3930497** (`phone_number_id 1241245049065370`, `CONNECTED`,
`CLOUD_API`, `LIVE`, quality `GREEN`, `TIER_250`). Three live findings:

- **A display-name change is invisible until the number is re-registered.** The operator had
  edited the name repeatedly overnight and it "kept reverting". The API showed
  `new_display_name: "MZV AI Receptionist"`, `new_name_status: AVAILABLE_WITHOUT_REVIEW`: it
  had been cleared all along, and nobody had called `POST /{id}/register`, which Meta requires
  (within 14 days) to apply it. Every edit restarts the review and counts against 10 changes
  per 30 days. **Read `new_name_status` before editing again.** One register call fixed it:
  `verified_name` is now "MZV AI Receptionist".
- **With two-step verification off, the register call's `pin` *sets* the PIN** (Meta: "This
  will be the newly verified business phone number's two-step verification PIN"). There's
  nothing to "find". The WhatsApp Manager "Turn on" button was greyed out only because the
  business email was unverified. The PIN lives in `.env` as `WHATSAPP_REGISTER_PIN`.
- **`code_verification_status: EXPIRED` did not block registration.** It stays `EXPIRED` on a
  `CONNECTED` number that registered fine.

The dead project's app `Distro_Agent` (`2740262769682434`) was subscribed to the WhatsApp
account and would have received every message sent to the number. It was unsubscribed
(`DELETE /{waba}/subscribed_apps`, made with a token that `debug_token` showed was minted for
that app); `subscribed_apps` is now empty. **Still owed:** a new Meta app for this project, and
a never-expiring system-user token minted *for that app*. The current token belongs to the
dead app and expires 2026-12-02. Then `WHATSAPP_APP_ID`, `WHATSAPP_APP_SECRET`,
`WHATSAPP_VERIFY_TOKEN`, and the Step 0.3 payload capture.

### Step 2 — done, offline-tested (2026-10-03; 1347 tests, ruff clean)

- **`app/channels/whatsapp_schema.py`:**
  - `parse_webhook` → `InboundMessage` / `StatusUpdate` / `AccountEvent` / `EchoMessage` /
    `OtherChange`. It never raises on content: a malformed item is skipped and logged by shape
    only, and the rest of the batch survives.
  - Builders for text, reply buttons, list, CTA URL, carousel and the read receipt. They
    **validate and never truncate**; `truncate()` is provided for the renderer.
  - `graph_url` is the one URL builder, and it refuses non-digit ids.
  - `classify_error` covers 32 Meta codes.
  - `redacted()` is an **allowlist** (structural keys survive, every other string and both
    coordinates are replaced). It is tested to strip numbers, names, text, captions,
    addresses and media URLs.
- **`app/channels/whatsapp_api.py`:** `send`, `mark_read_typing`, `download_media`,
  `number_info`, `subscribed_apps`. Errors are `WhatsAppSendError` with
  `code` / `category` / `retryable`.
- **Fixtures** (`tests/fixtures/whatsapp/`, 14 payloads) are **built from Meta's documented
  examples, not captured.** Step 3's live capture adds real ones beside them; the fixture
  README says so.

Two deviations from the plan, both deliberate:

- **The bearer goes on each request, not into a per-token client.** The plan said "token
  fingerprint in the cache key". A single pooled `whatsapp-graph` client with no base URL and
  no credential is simpler and strictly safer: no client object ever holds a token. Tested:
  interleaved sends for two bots each carry their own bearer and their own number in the path.
- **New, not in the plan: a media-host allowlist.** Meta now puts a download `url` inline in
  media webhooks, and `download_media` uses it. Our bearer is only attached when that URL is
  `https` on a Meta media host (`*.fbsbx.com`, `*.facebook.com`, `*.fbcdn.net`,
  `*.whatsapp.net`); a suffix-trick host is refused. **Mutation-checked:** loosening the
  check fails all four guard cases. Media size is capped while streaming, and a declared
  `file_size` over the cap is refused before downloading.

⚠️ VERIFY items **closed by Meta's docs** (2026-10-03):
- the reply-button body is **1024**;
- carousel and reply-button image headers accept a plain **`link`**, with no upload needed;
- 131047 = outside the window, 131056 = pair rate limit, 190 = token expired;
- inbound media includes an inline `url`.

**Still open (need a live send):**
- the CTA URL body limit (assumed 1024);
- the maximum quick replies per carousel card (capped at the documented 2);
- whether a quick-reply carousel card really takes `"type": "cta_url"` (Meta's own example
  does, so it's copied verbatim);
- whether `tel:` works in a CTA URL;
- the typing indicator's lifetime and whether it's billed;
- the test number's recipient limit;
- whether the inline media `url` accepts our bearer.

Tests: `tests/test_whatsapp_schema.py` (61), `tests/test_whatsapp_api.py` (24).

### Step 3 — done offline, smoke-tested on a real local server (2026-10-03; 1386 tests)

- **`app/channels/whatsapp.py`**, registered before the admin catch-all:
  - `GET /whatsapp/webhook` echoes `hub.challenge` as plain text, and only when the
    verify token matches (`compare_digest`; an unset token refuses everything).
  - `POST /whatsapp/webhook`:
    - caps the body at 3 MB;
    - checks `X-Hub-Signature-256` over the **raw bytes** before parsing (a re-serialised
      body is refused, and a non-ASCII forged header gives a 401, not a 500);
    - de-duplicates by message id;
    - routes through `resolve_whatsapp_number`;
    - answers 200 for everything signed.

  Both routes 404 while `WHATSAPP_ENABLED=false`, and an unset app secret gives a 503. A
  refused number is logged once per process, not once per message. **Mutation-checked:**
  forcing the signature check to "valid" fails every forged-signature test.
- **`app/channels/whatsapp_turns.py::accept`** is the runner's front door and returns
  immediately. In this step it only logs shape (type and kind, never content); Step 4 fills it
  in behind the same signature.
- **Found while building it: a second query-string log leak.** uvicorn's access logger writes
  the full query string, and Meta's verification GET carries our verify token in one.
  `QuerySecretFilter` (`app/middleware.py`) is installed on `uvicorn.access` and rewrites
  `hub.verify_token=` values. Proven on a **real uvicorn process**, not only a unit test: the
  live access line read `hub.verify_token=<redacted>`, and the real token appeared nowhere in
  the log.
- **Found while building it: an empty `WHATSAPP_CAPTURE_DIR=` parsed as `Path(".")`.** That
  would have silently written raw customer payloads into the working directory from a
  `.env.example` copy. A validator now treats empty as off. Production preflight refuses
  capture entirely, and `.whatsapp-captures/` is gitignored.
- **`/privacy` and `/data-deletion`** (`app/channels/legal.py`), which Meta requires before
  publishing:
  - the text lives in `content/legal/*.html` and states the code's real retention (48h
    conversation memory, 30-day chat and call transcripts, from `0004`/`0006`);
  - placeholders are HTML-escaped, and the contact email renders as an escaped `mailto:`;
  - an unset `LEGAL_CONTACT_EMAIL` shows a visible note rather than an invented inbox, and
    production preflight requires it once WhatsApp is on.

**Live smoke on a real local server, with real `.env` credentials:** verify gave 200 and the
challenge, a wrong token 403, a signed POST 200, a forged POST 401, `/health` showed
`whatsapp: ready`, and both legal pages rendered with no unfilled placeholder.

**Still owed (live):** deploy, Meta "Verify and save", subscribe the app to the WhatsApp
account, publish the app, and capture real payloads.

### Steps 4–6 — done, offline-tested (2026-10-04; 1453 tests, ruff clean)

Built together because none delivers a reply alone.

- **Step 4, the runner (`app/channels/whatsapp_turns.py`).** `accept` never blocks and never
  raises.
  - **One turn per conversation:** messages arriving mid-turn are coalesced into the next one.
    Mutation-checked: removing the coalescing fails both coalescing tests.
  - Read receipt plus typing go out first; then
    `stream_turn(channel="chat", surface="whatsapp", caller_number=…)`; then render and send
    in order.
  - **Sending:** a retryable failure is retried once (6s for pair-rate 131056); a permanent one
    stops the rest of the reply rather than sending half of it.
  - **Fixed, model-free replies** for voice notes (until Step 11), unsupported types and the
    per-customer cap. Reactions and stickers get nothing.
  - Deliveries older than 23h are dropped; those older than `stale_after_minutes` get the
    apology prefix.
  - **Turns end safely:** a 60s turn timeout, and the `error` event, both give the fixed
    apology, never the exception text.
  - **Transcripts** go to `chat_sessions` / `chat_messages` now, marked `origin="whatsapp"`,
    until 0013 adds the real columns.
  - **Lifecycle:** `drain()` runs first in `lifespan` shutdown, and every WhatsApp bot is
    warmed at boot.
- **Step 5, the renderer (`app/channels/whatsapp_render.py`).** A pure function over D3's
  table, with 41 tests.
  - Ids are self-describing: `r:<text>` sends the text back, and `f:<flow>` replays a flow at
    zero LLM requests.
  - Long labels are cut, with the full text in the row description; labels that collide once
    cut fall back to a list.
  - Carousels need images and uniform buttons, otherwise they degrade to buttons or a list.
    The same reply on two cards is disambiguated by card title.
  - Deterministic markdown → WhatsApp conversion.
- **Step 6, the brain plumbing.** `stream_turn` / `thread_config` gain `surface` and
  `caller_number`, both read only by the prompt and the recorded channel (D1 holds: no graph
  node branches on them).
  - `${surface_rule}` sits in the shared template beside `${ui_rule}` and is auto-appended to
    overrides.
  - The caller line ("The customer is messaging from +…") is unconditional, like the live date.
  - `record_channel_from_config` makes bookings and escalations record `channel="whatsapp"`.
  - **New, not in the plan:** `escalate` falls back to the WhatsApp caller's number when the
    model passes no `callback_number`. Before this, the staff alert said "unknown" for a
    customer whose number we always know.

**Two behaviours tests corrected:**
- **A tapped reply button runs as its own turn,** never merged with typing (`_Item.discrete`).
  The first version merged an `r:` tap into the surrounding text because it decodes to plain
  text.
- **The brain already absorbs a raising model** (`reason.py` retries, then its spoken fallback
  line), so the adapter's apology path is reached through the `error` event, not a model
  exception.

### Live: webhook verified, Meta's test delivery accepted (2026-10-04)

- **Meta verified the webhook.** `facebookplatform/1.0` sent
  `GET …?hub.mode=subscribe…` through the user's own ngrok tunnel and got 200. The
  verify-token value was `<redacted>` in the real access log.
- **Meta's "Test" button for `messages` produced a signed POST** from `facebookexternalua`,
  answered 200. Since 200 is only returned after the HMAC check, **the app secret is proven
  correct.** Its sample number (`123456123`) is unknown, so it was correctly not answered.
- **That real payload exposed a gap no doc example showed: business-scoped user IDs.**
  - Meta's test carried `contacts[].user_id` and `messages[].from_user_id`. Since April 2026
    every message carries the customer's **BSUID** (`CC.` plus up to 128 alphanumerics,
    scoped to our portfolio).
  - With WhatsApp usernames (rolling out from June 2026), **a username adopter arrives with
    no `from` / `wa_id` at all**, unless this number exchanged messages with them in the last
    30 days, or they're in the contact book.
  - The parser required `from`, so it would have **silently dropped every such customer.**

  Fixed:
  - `InboundMessage.wa_id` is optional, and `user_id` was added.
  - `customer_key` (the BSUID, else the phone) keys the conversation queue, the caps and the
    thread, so a customer whose number appears or disappears under the 30-day rule stays in
    one conversation.
  - `reply_address` prefers the phone (Meta: `to` takes precedence).
  - The envelope puts a BSUID in `recipient` instead of `to`. ⚠️ VERIFY on a live send:
    Meta's doc still marks BSUID sending "coming soon" despite naming July 2026.
  - A username adopter gets **no** caller line, so the model asks for a number if a booking
    needs one.
  - BSUIDs are redacted like phone numbers.

  **Mutation-checked:** re-requiring `from` fails both username-adopter tests. Two fixtures
  were added (`text_with_bsuid`, `text_username_adopter`).
- **Not handled yet:** the `user_changed_user_id` system webhook (a BSUID is regenerated when
  a customer changes number). Today that customer simply starts a new conversation, which is
  acceptable, and noted for Step 7's durable session lookup.

### Live glitches #3 and #4 — fixed for every bot, offline-tested + measured (2026-10-04; 1482 tests)

The first real conversations on hotel-mzv's number turned up two problems the user ranked
as the main ones. Both are fixed where every bot and every channel gets the fix, not in
the WhatsApp adapter alone.

**#3: every time was offered twice.** The model offered "1:30pm" / "2:00pm" / "2:30pm" as
buttons, `check_availability`'s slot chips said "Sunday Oct 4 at 1:30pm"…, and the renderer
merged both into one six-row list. The web widget renders both event types on one message
too, so it had the same bug.
- `stream_turn` (`app/brain/runner.py`) now holds a turn's `suggestions` until the end and
  **drops them when the model offered buttons itself** (an `actions` artifact or a flow's
  actions). One rule in the brain covers WhatsApp, the widget and any future surface.
- The WhatsApp renderer also prefers the model's buttons (`options or _slot_options(...)`)
  as a second line of defence.
- `_UI_RULE` now says the buttons ARE the list (never also type the choices out) and that
  every label must stand alone ("Sun 4 Oct, 1:30pm", not "1:30pm"), because a WhatsApp list
  row is often all a customer sees of that choice.
- Tests: `tests/test_offer_precedence.py` (chips with no buttons, suppression with buttons,
  voice unaffected), mutation-checked.

**#4: a "Hi" took ~12s and a booking turn ~15s.** Profiled cold vs warm on the real stack:
- **Cold caches, every 5 minutes, on every bot.** The MCP tool list (3.2s cold:
  hotel-mzv has an unreachable `demo` server configured) and the Cal.com MCP session were
  loaded synchronously on the first turn after any 5-minute pause. WhatsApp has no
  handshake to warm them from, unlike the widget and voice socket.
  Fix: `keep_warm_loop` (`app/brain/warmup.py`, started by `lifespan`), which refreshes
  **every active bot** ahead of its TTLs. `KEEP_WARM_INTERVAL_SECONDS=120`; refresh-ahead
  at half the shortest TTL, so nothing reaches 300s old (at 60% the defaults sat exactly on
  the boundary and tripped the loop's own warning at boot, found on the first real start).
  - `load_mcp_tools(max_age=...)` and `keep_session_warm(...)` are the refresh-ahead hooks.
  - A renewed Cal.com session retires the old one after a 60s grace period, not
    immediately, because a customer's turn may still be mid-call on it.
  - Bots are warmed one at a time, so the loop never stampedes MCP servers on the single
    event loop.
- **Network round trips in front of the reply.** The read receipt and three transcript
  writes ran in front of or behind every turn. Now the read receipt runs concurrently with
  the turn, and transcript writes go through a per-conversation queue (`_persist`): off the
  reply path, but still in order, with the session row before the messages that
  reference it.
- **A timing line per turn**, with no content and no customer identifiers:
  `WhatsApp turn bot=… in=… brain=…ms (first_token=…ms llm_requests=…) send=…ms out=… total=…ms`.
  "It felt slow" is now a number.

Measured on the real stack (Supabase, Gemini, Cal.com; Meta stubbed), TTLs shortened to
20s so a real 25s pause expires them exactly as a 5-minute pause does in production:

| Turn | Keep-warm off | Keep-warm on |
|---|---|---|
| "Hi", first message after boot | 12.1s (first token 10.4s) | 5.6s (first token 4.0s) |
| "Hi again" after a pause past every TTL | 6.0s | 3.4s (first token 2.2s) |

A warm turn's remaining ~3.0s, traced call by call:
- 0.2s checkpointer read;
- 1.15s to Gemini's first byte;
- about 1s generating the rest of the reply;
- about 0.6s of sequential checkpoint writes at ~200ms each.

**Two levers this code can't pull, both recorded so nobody goes looking for them in it:**
- **Geography.** Every checkpointer round trip is ~200–430ms from this dev box in Karachi to
  us-east-1, and a turn makes several. Deployed beside the database (Railway us-east4),
  they're milliseconds. Measure latency on the deploy, not on the dev box.
- **Gemini free-tier variance.** The identical request took 1.15s to first byte on one run
  and 5.87s on the next. It isn't thinking time: `gemini-3.1-flash-lite` spent **zero**
  thinking tokens at its default level and at `minimal` across 20 paced calls, and the
  medians were within noise (1.11–1.15s against 1.15–1.67s). `GOOGLE_THINKING_LEVEL`
  shipped anyway, unset by default, because `gemini-3.1-pro` defaults to *high*.
  The free tier is also **15 requests per minute per model** (hit during this
  measurement). At 1–2 requests per turn, that's the platform's real throughput ceiling
  until billing is on.

**Bugs found by these tests:**
- A retiring Cal.com session's close task **cancelled before its first step never entered
  its `try`**, so its `finally` never ran. Shutdown right after a keep-warm swap would
  have leaked the session.
  `_retiring` now holds the session itself (`dict[task, session]`), and shutdown closes
  it directly.
- An empty `GOOGLE_THINKING_LEVEL=` (the shape `.env.example` ships) failed the `Literal`
  and would have crashed the boot. It now means "unset", like `WHATSAPP_CAPTURE_DIR`.
- `test_messages_arriving_mid_turn_are_coalesced_into_the_next` held the turn at the read
  receipt. Once the receipt moved off the critical path, the test passed only by timing.
  It now holds the turn at the send.

**Mutation-checked:**
- putting back the blocking read receipt fails `test_the_reply_never_waits_for_the_read_receipt`;
- an inline transcript write fails `test_transcript_writes_are_off_the_reply_path_and_still_in_order`;
- the retire bug failed `test_shutdown_closes_sessions_still_in_their_grace_period` before
  the fix.

**Found during measurement, and the user's action:** hotel-mzv's Cal.com OAuth grant is
dead. The token endpoint returns `invalid_grant` for the refresh token stored in Vault, and
no rotation-race retry fired, so the stored value itself is spent. It was alive earlier the
same day. The likely cause is the documented hazard: two processes (a profiling script and
the local server) shared one grant, and Cal.com may revoke the whole grant when a spent
refresh token is replayed.
- Fix: `python -m scripts.authorize_calcom --tenant hotel-mzv` (interactive).
- Rule going forward: **never run a second process against a live `mcp_calcom` tenant
  while the server is up**. Profile against a stub-provider bot instead.

**Reconciled with Phase 9.6 (built in parallel the same afternoon, `plans/phase9.6.md`).**
Every change of both phases survived in the files they share. Two interactions needed a
guard, each tested and mutation-checked (1537 tests):
- Keep-warm asks every active bot for its hours, and a no-calendar bot
  (`booking.provider: "none"`, 9.6's new default) raised `NotImplementedError` with a
  WARNING every cache cycle. `availability_schedule_for` now returns `None` for it.
- The WhatsApp rule's "This chat is the booking confirmation" is added only when the bot
  has a calendar, so a no-calendar bot doesn't present a staff request as a booking.

**Quieter logs (2026-10-04, after the first real start with keep-warm).** One boot printed
~150 lines, nearly all of them repeats:
- the `mcp` SDK's INFO handshake chatter, including the MCP server's session id;
- a full traceback for hotel-mzv's local `demo` server, which isn't running;
- a full traceback for the dead Cal.com grant;
- one "warmed" line per bot.

Keep-warm would have repeated the tracebacks every few minutes, forever. Fixes:
- `mcp` and `google_genai` are now WARNING-only (`google_genai` logged "AFC is enabled" on
  every model call).
- A recurring failure is one WARNING naming the real cause, then DEBUG with the traceback
  until it recovers, then one INFO line (`app/log_once.py`). This applies to MCP load,
  MCP secret and OAuth failures, the Cal.com token endpoint, and the Cal.com keep-warm.
- Keep-warm prints one summary line after its first pass instead of one line per bot.
Mutation-checked; 1540 tests.

**Keep-warm made parallel (2026-10-04).** The first real start showed a round taking 14.1s
for six bots, two of them 13s between them (Harbor View's and hotel-mzv's MCP servers are
slow to connect). One at a time, a round lasts as long as every bot's warm-up added
together, and each new bot with slow servers eats into the ~30s of headroom until caches
expire before they're renewed.
- Bots are now warmed `KEEP_WARM_CONCURRENCY` (default 4) at a time. That's bounded on
  purpose, so it never hits every MCP server and Cal.com at once on the event loop
  customers' turns share.
- A round starts every `interval` seconds however long the previous one took.
- A bot still warming from the last round is skipped, not restarted (one WARNING, once).
  It never holds up the others.
- Shutdown cancels anything still in flight.

Mutation-checked:
- forcing one at a time fails the concurrency test;
- waiting for every bot fails the hung-bot test;
- restarting in-flight bots fails the hung-bot test.

1542 tests. Not measured on the real stack: a second process would share hotel-mzv's
Cal.com grant with the running server, which is what killed it earlier today. The boot
summary line is the measurement.
