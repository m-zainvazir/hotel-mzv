# CLAUDE.md — AI Receptionist

Persistent project context for Claude Code. Read this **and** `AI-Receptionist-Build-Plan.md` at the start of every session. The plan doc is the canonical spec; this file is the quick-reference + coding conventions.

## What we're building
A multi-tenant AI receptionist: one LangGraph "brain" that serves both **phone** (Vapi Custom-LLM mode) and **chat** (web / WhatsApp), for many businesses at once. It answers calls, understands domain-specific requests (e.g. electrician jobs), books jobs, sends confirmations, and escalates emergencies. Full detail lives in `AI-Receptionist-Build-Plan.md`.

## Core principle
**One brain, two channels.** All logic lives in the LangGraph graph. Vapi and the chat widget are thin adapters. Never put business logic in a channel adapter.

## Tech stack (decided)
- **Reasoning model:** Groq — Llama 3.3 70B Versatile. Keep it provider-agnostic; allow a config-level fallback to gpt-4o-mini for hard multi-tool turns.
- **Framework:** LangGraph (Python) + FastAPI — this is the single deployed service ("under one roof").
- **Voice:** Vapi in Custom-LLM mode → our OpenAI-compatible `/chat/completions` **SSE** endpoint.
- **STT/TTS:** Deepgram + Cartesia (via Vapi). Cartesia also does per-tenant voice cloning.
- **DB:** Supabase Postgres — multi-tenant, Row-Level Security, Vault for secrets.
- **Booking:** Cal.com by default, behind a `BookingProvider` interface (Google Calendar optional, deferred). Supabase holds the authoritative `jobs` row; Cal.com's booking `uid` is a link, not the record.
- **SMS / escalation:** Twilio + Vapi warm transfer.
- **MCP:** `langchain-mcp-adapters` `MultiServerMCPClient`, with a per-tenant server registry.

## Non-negotiable conventions
1. **Stream everything.** The graph emits tokens as Groq produces them. The first spoken response must **never** wait on a tool call — acknowledge, then act.
2. **Two tool tiers.** Critical path (`check_availability`, `book_job`, `send_confirmation`, `escalate`, `is_emergency`) = native, typed, validated tools. Long-tail integrations (Sheets, scrapers, CRM) = MCP. *Conditional* native tools (`search_knowledge`, `offer_actions`, `start_flow`, `offer_cards`) sit inside tier 1 but are bound only for tenants that configured them — see `native_tools_for`, and `ALL_NATIVE_TOOLS` for why the distinction is load-bearing.
3. **Tenant isolation.** Every table and every query carries `tenant_id`; enforce Supabase RLS as defense-in-depth. One tenant must never see another's data, MCP servers, or secrets.
4. **Provider-agnostic brain.** No vendor-specific logic in graph nodes. Swapping Vapi→Retell, Groq→OpenAI, or Google Calendar→Cal.com must not touch the graph.
5. **Secrets** live in env vars / Supabase Vault, never in code. Per-tenant credentials are encrypted.
6. **Voice cloning requires stored written consent.** No exceptions.

## Repo layout
See §18 of the plan: `app/brain` (graph, nodes, prompts), `app/channels` (vapi_llm, chat + widget_auth, webhooks), `app/tools` (native + `booking/` provider interface), `app/mcp`, `app/tenancy`, `app/db`, `app/main.py`, `widget/` (Preact/TS chat widget, bundled with Vite), `scripts/` (onboarding), `infra/`, `tests/` (incl. tenant-isolation + latency tests).

## Build phases
Follow §15 of the plan in order: 0 Prereqs → 1 Brain skeleton → 2 Vapi voice → 3 Real tools → 4 Multi-tenancy → 5 Chatbot → 6 MCP → 7 Deploy → 8 Admin/analytics. Each phase has an acceptance criterion — meet it before moving on. **Phase 8's scope changed from §15's original "avatar + analytics + admin"**: the video avatar moved to `plans/phase10.md` item 13 by client decision, and turned out to be well-timed — Vapi discontinued its Tavus integration (20 Jun 2025), so §12's premise for it ("Tavus, already integrated with Vapi") is stale regardless. Phase 8 shipped analytics + per-tenant admin only.

## Latency budget
Target 600–800ms end-of-speech → first audio (§13). Protect it with streaming + acknowledge-then-act, native tools on the critical path, and region co-location.

## Pending decisions (confirm with the user before they block you)
Per §16: whose voice to clone (+ consent). Booking provider is
decided — Cal.com (not the plan's original Google Calendar recommendation) — see
Current state. Chat is decided too: web widget only for now (Phase 5) — WhatsApp is
explicitly deferred, not undecided (`plans/phase10.md` item 4), pending a Twilio
WhatsApp sender and the same client go-ahead SMS itself is waiting on. Avatar is
decided too — wanted, but later (`plans/phase10.md` item 13), not Phase 8.

## Environment gotcha (this Windows dev box)
- **`uuid_utils` must be 0.12–0.15 here.** Windows Application Control blocks the compiled
  DLL in builds **0.16+** (`ImportError: DLL load failed while importing _uuid_utils: An
  Application Control policy has blocked this file`). langchain-core 1.x hard-imports it, so
  one blocked build breaks *every* import, not just the offender. Core 1.x needs `>=0.12`;
  0.12–0.15 load fine, 0.16/0.17 don't. The `google` extra caps it (`<0.16` on win32). If
  imports suddenly die after any `pip install`, check `uuid_utils.__version__` first. Linux
  deploy is unaffected.
- **Installing an extra can silently upgrade the whole stack.** `pip install -e ".[google]"`
  pulls langchain-core/langgraph/langsmith up to the 1.x line (needed for Gemini 3.x thought
  signatures). If ToolNode import fails (`cannot import name 'ToolNode'`), the langgraph /
  langgraph-prebuilt files half-installed — `pip install --force-reinstall --no-deps
  langgraph langgraph-prebuilt` fixes the layout.
- **Gemini model choice matters.** 3.x models (incl. `gemini-3.1-flash-lite`) require
  "thought signatures" on multi-turn tool calls — only langchain-google-genai **4.x**
  supports them; older versions 400 on the second tool turn. 2.x Gemini models work on any
  version but have low free limits. Confirm the active model with
  `python -m scripts.check_model` and the CLI banner (`model=provider/name`).

## Meta / WhatsApp tooling (WhatsApp Business Tools MCP)
- **Configured for this project at local scope** (private to the operator's machine, not in
  the repo): `claude mcp get whatsapp-business-tools`, endpoint
  `https://mcp.facebook.com/whatsapp_business_tools`, tools prefixed `whatsapp_biz_`. It signs
  in with the **operator's own Meta developer login (OAuth) and acts as them**, with admin
  reach over every business and WhatsApp account they administer. Meta beta, added
  2026-10-04; if its tools are missing, run `/mcp` → `whatsapp-business-tools` → Authenticate.
- **Use it for Meta-side work** in any session: phone-number status, display name and
  `new_name_status`, webhook configuration, subscribed apps, templates, messaging limits. Do
  this rather than asking the operator to click through WhatsApp Manager or the App Dashboard.
  Reads are fine to run.
- **Every write is an outward action — confirm first:** registering or deregistering a
  number, changing webhooks, creating templates, sending a message. Registration is capped
  at 10 attempts per 72h per number (error 133016 locks it out for 72h).
- **Never part of the bot runtime.** Customer messages arrive by webhook
  (`app/channels/whatsapp.py`) and replies go out through `app/channels/whatsapp_api.py` with
  the system-user token. Never add this server to a tenant's `mcp_servers`: a prompt-injected
  model holding the operator's admin login could re-register numbers or repoint webhooks.
  The account's ids live in `plans/phase9.5-whatsapp-deployment.md` (Step 0 record).

## Commands
- Setup: `python -m venv .venv && pip install -e ".[dev]"`, then `cp .env.example .env`
- Dev server: `uvicorn app.main:app --reload` (health check at `GET /health` — reports
  `store` and `checkpointer` as `"memory"`/`"supabase"`/`"postgres"`). On this Windows box,
  if Device Guard blocks `.venv/Scripts/uvicorn.exe` ("blocked by your organization's
  Device Guard policy"), run it through the interpreter instead — same server, no
  separate `.exe` for the policy to flag: `python -m uvicorn app.main:app --reload`.
- Terminal chat: `python -m scripts.chat_cli [--tenant <id>] [--channel voice] [--show-tools]`
- LangGraph Studio: `pip install -e ".[studio]"` then `langgraph dev` (config in `langgraph.json`)
- Durable checkpointer: `pip install -e ".[postgres]"`, set `DATABASE_URL` (Supavisor
  **session**-mode pooler, port 5432 — see the gotcha below)
- Sync tenant JSON → Supabase: `python -m scripts.sync_tenants [--tenant <id>]`
- Onboard a new tenant: `python -m scripts.onboard_tenant --config <file.json> [--dry-run]
  [--calcom-api-key ...] [--voice-sample ... --consent-url ... --consent-owner ...
  --consent-granted-by ...] [--provision-vapi]`
- Build the chat widget: `npm --prefix widget install && npm --prefix widget run build`
  (writes `widget/dist/widget.js` + `.buildhash`, both committed — see `widget/README.md`).
  Re-run after any `widget/src` edit; `tests/test_widget_bundle.py` fails if you forget.
- Tests: `pytest` — runs without any API key (scripted chat model in `tests/conftest.py`)
- Lint/format: `ruff check .` and `ruff format .`
- Build the deploy image: `docker build -f infra/Dockerfile .` (from the repo root — every
  `COPY` path is root-relative). Regenerate the lockfile after any `pyproject.toml` dependency
  change: `docker build -f infra/Dockerfile --target deps -t air-deps .` then
  `docker run --rm air-deps pip freeze | grep -vi '^ai[-_]receptionist' > infra/requirements.lock.txt`
  — must run inside the Linux image, never `pip freeze` from the Windows dev `.venv` (see
  `infra/README.md`).
- Load/latency test: `python -m scripts.loadtest --base-url <url> --endpoint chat|voice
  --concurrency <n> --turns <n> --scenario question|booking|emergency`

## Current state
**Phases 1–2 done. Phase 3 booking is live; SMS/warm-transfer are code-complete but
not yet turned on.** Graph is `resolve_tenant → emergency_check → reason ⇄ tools`. All
five native tools are live. `hotel-mzv` is **genuinely booking against a real Cal.com
calendar** — `booking.provider: "calcom"`, `booking.event_type_id: 6446177`
(`content/tenants/hotel-mzv.json`), verified end to end including duration correctness
for all six services and a live `chat_cli` run. `northside-plumbing` stays on the stub.
`notifications.provider` is still `"stub"` on both — **Twilio is deliberately not wired
up** (client decision, not a technical blocker; `TwilioNotifier` is implemented and
tested against mocks in `tests/test_twilio_notifier.py`, just not turned on for any
tenant). Flipping a tenant's notifier live is the same one-word JSON edit
(`content/README.md` § "Going live") whenever that changes.

**Two real-account findings baked into `app/tools/booking/calcom.py`, worth knowing
before touching it again:**
- Cal.com validates attendee-email **deliverability**, not just syntax — a made-up
  domain gets a flat 400 ("This email address cannot receive mail"). The synthesized
  placeholder (`booking_placeholder_email_domain`, `Settings`) defaults to `example.com`
  (IANA's reserved, always-resolvable domain) for exactly this reason — don't change it
  to another made-up domain without testing against a live account first.
- Cal.com rejects `lengthInMinutes` **outright** (not just wrong values) on any event
  type without multiple durations enabled — `_post_booking` retries once without the
  field on that specific error text, and the existing start/end reconciliation takes
  Cal's own (possibly shorter) actual duration from there. Event type `6446177` had
  `lengthInMinutesOptions` enabled via `PATCH /v2/event-types/{id}` (the API supports
  this directly — no dashboard click-through needed) to give every hotel service its
  correct duration.

`hotel-mzv` is now a real hotel tenant (rooms, restaurant, spa, event space, airport
transfer) — converted from its original electrician-shaped seed data.

**User-editable content is consolidated in `content/`** (see `content/README.md`): the system
prompt (`content/system-prompt.md`, a `${placeholder}` template loaded by
`app/brain/prompts/system.py`), tenant configs (`content/tenants/`, path from
`settings.content_dir`), and acknowledgement phrases (`content/acknowledgements.json`). All
hot-reload via mtime-keyed caches — edits apply next turn, no restart. `.env` (model + keys)
stays at repo root. The Dockerfile must `COPY content ./content`.

Voice is wired end to end: `app/channels/vapi_llm.py` is a real OpenAI-compatible
`/chat/completions` SSE shim, `webhooks.py` records `calls` from end-of-call reports, and
`scripts/provision_vapi.py` creates the assistant. Web call and phone call are the same
assistant — attaching a number is what adds PSTN.

**Phase 4 (Supabase, RLS, per-tenant secrets, durable checkpointer) is done and
live-verified against a real Supabase project — see `plans/phase4.md`.** In order:

- **Two doors into one Postgres instance.** PostgREST over raw httpx (`app/db/supabase_store.py`,
  `app/tenancy/secrets.py`, `app/tenancy/sync.py`) for everything tenant-scoped; `psycopg`
  (`app/db/checkpointer.py`) reserved *only* for the LangGraph checkpointer, which needs a
  real transactional connection PostgREST can't give it. Don't blur this line — it's what
  keeps the compiled `psycopg` dependency optional (see below).
- **`get_store()` lives in `app/db/factory.py` now**, not `app/db/memory_store.py` — it
  returns `SupabaseStore` when `SUPABASE_URL` is set, `InMemoryStore` otherwise, and is a
  **hard boot failure** (`app/main.py`'s lifespan) if `APP_ENV=production` with no
  `SUPABASE_URL`. Application code imports `get_store` from `app.db.factory`; test fixtures
  import the concrete `InMemoryStore` singleton from `app.db.memory_store` directly, so
  tests are immune to whatever a given test's settings happen to be.
- **RLS is real, not decorative.** `app/db/auth.py` mints a short-lived HS256 JWT per
  request carrying `tenant_id` + `role: app_backend`; every table has `FORCE ROW LEVEL
  SECURITY` (not just `ENABLE`) plus a `tenant_id`-scoped policy. Live-verified: a
  cross-tenant read comes back empty, a cross-tenant write is rejected by `WITH CHECK`.
- **Per-tenant secrets are live.** `hotel-mzv` and `northside-plumbing` can each have their
  own `CALCOM_API_KEY`/Twilio credentials in Vault (`app/tenancy/secrets.py`); a tenant with
  none configured falls back to the shared `.env` value, but a **vault error never falls
  back** — that would silently book a different tenant into whoever's account the env key
  belongs to. Verified live: two tenants resolve to genuinely different Cal.com credentials.
- **The checkpointer is durable when `DATABASE_URL` is set**, optional (`pip install -e
  ".[postgres]"`) and self-degrading — any failure (missing dependency, bad connection)
  falls back to `InMemorySaver` with a WARNING, never a crashed boot. Live-verified: a
  checkpoint written by one process is readable by a completely separate one (genuine
  restart survival), and the tables land in a dedicated `langgraph` Postgres schema, never
  `public` (PostgREST exposes everything in `public` — leaving them there would make every
  transcript readable with the anon key).
- **`scripts/onboard_tenant.py` and `scripts/sync_tenants.py` are real and live-tested** —
  onboarding writes the tenant JSON, syncs it to Supabase, stores per-tenant secrets in
  Vault, and (given `--voice-sample` + consent) clones a voice, in one idempotent command.
- **Voice cloning is wired but unused** — `app/tenancy/voice.py` + the `voice_consents`
  table + a DB trigger (`0005_voice_consent.sql`) enforcing "no `voice_id` without recorded
  consent" are all live-verified, but no tenant has actually been cloned yet (needs a real
  audio sample + written consent — CLAUDE.md convention #6 has no exceptions).
- **Tenant *config* still reads from `content/tenants/*.json`, not Supabase.** The
  `tenants`/`services` tables exist and `sync_tenants.py` keeps them current, but nothing in
  the running brain queries them yet — flipping that is a one-line `TENANT_SOURCE=supabase`
  once live-verified, deliberately deferred (see the plan's "On the tenant read path" note).

**Phase 5 (Chatbot channel) is done — see `plans/phase5.md`.** `app/channels/chat.py`
now has two endpoints, not one:

- **`POST /chat/session`** is the public handshake: a tenant's widget key in, a
  server-minted `session_id` + short-lived HMAC session token out (`app/channels/
  widget_auth.py`, sign *and* verify — unlike `app/db/auth.py`, which only signs).
  Resolves the tenant, checks `Origin` against `tenant.chat.allowed_origins` when
  non-empty, and creates the `ChatSession` row before any stream starts — an unknown
  widget key is a clean 404, never a truncated stream after `200 OK`.
- **`POST /chat`** now accepts two callers via `require_chat_caller`
  (`app/channels/security.py`): a **widget** session token (tenant + session id come
  from the verified token, body `tenant_id`/`widget_key` ignored) or the **trusted**
  `API_AUTH_TOKEN` bearer (body-driven, exactly the pre-Phase-5 behaviour — this is
  what `chat_cli`/tests/server-to-server callers still use). Event filtering now
  matches voice: only `token`/`acknowledgement`/`suggestions`/`handoff`/`final`/`error`
  reach the browser — `tool_start`/`tool_result` are logged only.
- **`check_availability` is now `content_and_artifact`** too (same pattern as
  `escalate`), returning `(text, {"kind": "slots", "service": ..., "slots": [...]})`.
  The runner turns this into a `BrainEvent("suggestions")` a widget renders as
  quick-reply chips. Text is byte-identical to before; only the artifact is new.
- **`handoff` now fires on every channel**, not just voice — `_handoff_artifact`
  (`app/brain/runner.py`) used to filter out anything with `transfer: False`, which
  meant chat could *never* emit one (`SmsCallbackEscalator.can_transfer` is always
  `False`). The frame-emission decision moved to `app/channels/vapi_llm.py`, which now
  gates the `transferCall` frame on `event.data["transfer"]` itself; chat gets the same
  event and renders a `tel:` link instead.
- **The embeddable widget (`widget/`)** is a Preact + TypeScript bundle built with Vite
  into one dependency-free `<script>` tag (`widget/dist/widget.js`, committed — see
  `widget/README.md`). CORS is wide open on `/chat`/`/chat/session`
  (`allow_credentials=False`, so `allow_origins="*"` is legal); the real per-tenant
  boundary is `chat.allowed_origins`, checked once at the handshake.
- **Live-verified against the real stack** (real Gemini model, real Cal.com,
  `store: "supabase"`): the handshake, a full streaming turn with `suggestions`
  carrying real Cal.com slots, and event filtering all work end to end.
  `app/db/migrations/0006_chat.sql` (`chat_sessions`/`chat_messages`) is **applied and
  carrying real rows** — transcripts are durable now. Worth keeping in mind anyway: while
  it was unapplied, `_record_chat_message`/`astart_chat_session` failed with a 404 from
  PostgREST that was caught and logged and **never broke the stream** (confirmed live).
  That degradation path is still the design — a store failure must never kill a live
  conversation — so a future table/permission problem will be silent in exactly the same
  way, visible only in the logs.

**Phase 6 (MCP layer) is done — see `plans/phase6.md`.** `app/mcp/client.py` no longer
returns `[]` unconditionally; the long tail (CLAUDE.md convention #2) is live:

- **`langchain-mcp-adapters>=0.3`** is an optional extra (`pip install -e ".[mcp]"`),
  imported lazily inside `load_mcp_tools` — an `ImportError` degrades to no MCP tools
  with a WARNING, never a crashed turn. Its own dependency chain (`mcp` → `jsonschema` →
  `rpds-py`, `pyjwt[crypto]` → `cryptography`, `pywin32` on win32) probed clean on this
  box (Phase 6 Step 0), but the lazy-import fallback exists precisely because that isn't
  guaranteed on every box — see the `uuid_utils` gotcha below.
- **A real bug got fixed along the way, not just a new feature added:**
  `app/brain/graph.py` used to build `ToolNode(NATIVE_TOOLS)` once, at compile time, from
  a static list, while `reason` already bound a per-tenant tool set every turn. Nothing
  exposed this before MCP existed, because nothing was ever bound outside that static
  list. `app/brain/nodes/tools.py` is the fix: a node that resolves the same tool set
  `reason` just bound (native + MCP) and builds `ToolNode` from it on every invocation.
  Reproduced and confirmed live by temporarily reverting to the old static node during
  development — see the CLAUDE.md gotcha below and `tests/test_mcp_tools_node.py`.
- **Two read paths behind `MCP_SOURCE`** (`"json"` default, `"supabase"` in production):
  unlike the full tenant-config read path (`TENANT_SOURCE`, still deferred), this one
  flipped early and deliberately — `app/mcp/registry.py::servers_for()` is only ever
  called from inside the already-async, already-gated, already-degrades-to-`[]`
  `load_mcp_tools`, so it carries none of the risk that kept `TENANT_SOURCE` parked.
  `scripts/register_mcp_server.py` adds/updates/removes a live tenant's server with one
  command — no redeploy — writing the row through the Supabase admin path and any
  credential into Vault via the existing `set_tenant_secret`.
- **HTTP-only by default.** `MCP_ALLOW_STDIO=false` refuses `transport: "stdio"` servers
  (a `command` string from tenant config is remote code execution on the one box holding
  every tenant's data) unless an operator opts in explicitly.
- **`${secret}` substitution, not an auth-style enum**, because real hosted MCP servers
  don't agree on where the credential goes — Tavily's takes it as a **URL query
  parameter** (`?tavilyApiKey=${secret}`), most others as a header. `${secret}` is
  substituted into both `url` and every `headers` value at connect time
  (`app/mcp/connections.py`), from a Vault secret resolved by reference — never inlined
  into tenant config or the `mcp_servers` table.
- **A tenant's resolved MCP tool list is cached with a fingerprint over the *resolved*
  connection set**, not just a TTL — see the CLAUDE.md gotcha below for why that's load-
  bearing (bind/execute consistency across the same turn), not just a latency
  optimization.
- **A first-party demo server** (`scripts/demo_mcp_server.py`, `FastMCP`, streamable HTTP,
  two canned hotel-shaped tools) proves the whole path with zero accounts — the
  acceptance criterion's live check runs against it.
- **Native tools stay native.** No tier-1 tool moved to MCP; `check_availability` /
  `book_job` / `send_confirmation` / `escalate` / `is_emergency` are unchanged.

Next: **all nine migrations are applied** (Phase 7 Step 10 re-created the project with
`0001`→`0007`; `0008`/`0009` landed with Phase 8 — verified live, see that section). What
remains here is to re-run `provision_vapi --tenant hotel-mzv` so the transfer number Vapi
will actually dial matches `emergency.escalation_phone` (needed once regardless of
Twilio, and blocked on a real non-`555` number). Twilio stays
parked until the client revisits that decision. Phase 4's own deferred items (a second
real Cal.com account to prove cross-tenant booking end-to-end, the actual voice clone,
the tenant read-path flip), Phase 5's and Phase 6's own (`plans/phase10.md`: WhatsApp,
per-key rate limiting once a usage-tier model exists, a concrete search/scraper MCP
server once a key exists) can land opportunistically whenever those inputs arrive.

**Phase 7 (Deploy + harden) is code-complete and offline-tested — see `plans/phase7.md`
(the full plan) and `infra/README.md` (the runbook). Not yet deployed anywhere.** In
order: a hardened multi-stage `infra/Dockerfile` now installs the extras production
actually needs (`postgres`, `mcp`, `google`) from a lockfile generated inside the Linux
image (`infra/requirements.lock.txt`, committed) instead of a bare `pip install .` with
none of them — the deployed image previously could use neither the durable checkpointer,
MCP tools, nor `LLM_PROVIDER=google`, invisible until someone actually ran the container.
`app/preflight.py` now fails the boot loudly, all at once, under `APP_ENV=production` if
`API_AUTH_TOKEN`/`VAPI_WEBHOOK_SECRET`/`WIDGET_SESSION_SECRET`/`PUBLIC_BASE_URL`/
`SUPABASE_JWT_SECRET`/an LLM provider key is missing — every one of those used to fail
*open* with no tie to `APP_ENV` at all. `/health` can now report `"degraded"` with a
`problems[]` list (checkpointer silently fell back to memory, widget bundle missing, MCP
unavailable) and moves `env`/`llm_provider`/`model`/the full tenant roster/`tracing`
behind the same `API_AUTH_TOKEN` bearer `/chat`'s trusted path uses; a new `GET /readyz`
actually touches the database, closing a hole in the original keep-alive plan (`/health`
alone never would have prevented a free Supabase project pausing after 7 idle days).
Structured JSON logs + request-id correlation (`app/middleware.py`) are real now, and two
PII leaks are fixed (an SMS body logged at INFO, a checkpointer failure log that could
have embedded `DATABASE_URL`'s password). `app/channels/ratelimit.py` adds in-process,
per-replica rate limiting on `/chat` and `/chat/session` (widget-token callers only — a
trusted caller is exempt, same as the Vapi routes). `LANGCHAIN_TRACING_V2` et al. are now
real `Settings` fields exported into `os.environ` by `lifespan` — see the gotcha below for
why they were silently inert before. `.github/workflows/ci.yml` and `keepalive.yml` exist for
the first time. `scripts/loadtest.py` drives `/chat` and `/chat/completions` over real
HTTP against a running server and reports p50/p95/p99 latency.

**Step 10 (Supabase re-creation) is done and live-verified.** The project is now on
`us-east-1` (was Asia) — chosen over keeping Asia or moving the *app* to Asia instead:
Vapi and the active LLM provider (Gemini, direct API — not Vertex AI) are both US/EU-
anchored with no region selector of their own, so co-locating the app + DB there is the
only lever actually under this project's control; moving the app near Pakistan instead
would add a second cross-continental hop on both the Vapi and model legs, not remove one.
All 7 migrations applied clean via a one-off `psycopg` script (no dashboard SQL editor
needed — `DATABASE_URL` was already the session-pooler URI). One real gotcha hit along
the way: **a freshly created Supabase project's `service_role` key is not
`SUPABASE_JWT_SECRET`.** They're both shown as "keys" in the dashboard but are entirely
different values — `SUPABASE_JWT_SECRET` is the legacy HS256 signing secret PostgREST
verifies `app/db/auth.py`'s tenant JWTs against, and pasting `service_role` there instead
produces a PGRST301 ("None of the keys was able to decode the JWT") that looks exactly
like a config problem, because it is one, just not the one it seems — the actual value
lives at **Project Settings → JWT Keys → Legacy** (a separate sidebar page from
**Settings → API Keys**, which only shows `anon`/`service_role`). Confirmed live on the
new project: `checkpointer: "postgres"`, `store: "supabase"`, `/rest/v1/checkpoints`
still 404s (schema isolation holds), `sync_tenants` pushed both tenants, and the Cal.com
Vault secret round-trips correctly scoped to `hotel-mzv` only (`northside-plumbing`
correctly gets nothing back). The old Asia project still exists, untouched — deleting it
is a separate decision, not part of this migration.

**Phase 7 is fully done — Step 11 (deploy) completed and live-verified.** Deployed to
Railway (`ai-receptionist` project, service connected to the GitHub repo for autodeploy,
region `us-east4`, one replica — matches the single-replica constraint). `railway.json`
pins the Docker builder to `infra/Dockerfile` and sets `healthcheckPath: /health`, since
Railway's auto-detection only looks for a root-level Dockerfile otherwise. Order followed
exactly as planned: domain reserved first
(`https://ai-receptionist-production-5cb4.up.railway.app`), every secret set as a Railway
variable (never baked into the image), `provision_vapi --tenant hotel-mzv` re-run against
that URL from the dev box, the resulting tenant JSON change committed, *then* deployed.

One real snag hit during provisioning, not a secrets issue: **Vapi's API rejects
`555`-prefixed numbers as a `transferCall` destination** ("must be a valid phone number in
E.164 format") — `555` is North America's reserved fictional-number exchange, and
hotel-mzv's `emergency.escalation_phone` (`+15551230911`) was always placeholder dev data,
same as its main line. `allow_warm_transfer` is now `false` for hotel-mzv until a real
escalation number exists — flipping it back is a one-field JSON edit + a `provision_vapi`
re-run, no redeploy needed. This exposed (again) that six tests across
`test_warm_transfer.py`/`test_native_tools.py`/`test_vapi_llm.py` were asserting on
hotel-mzv.json's *current* `allow_warm_transfer` value as if it were "the default" —
fixed properly this time by having every "enabled" test build that explicitly via
`model_copy` (or the `override_tenant` fixture, for anything that re-resolves the tenant
through `get_tenant_config` — a bare `model_copy` is invisible to that path). The tenant's
real config can now change without silently flipping unrelated tests again.

Confirmed live: `/health` shows `checkpointer: "postgres"`, `store: "supabase"`,
`problems: []` (production preflight passed clean); `/readyz` touches the real database;
the deployed `VAPI_WEBHOOK_SECRET` matches what's baked into the Vapi assistant (a wrong
secret 401s, the real one doesn't); and a real `/chat/completions` turn against the live
assistant id returns a correct, contextual answer from the real Gemini model. No phone
number is attached yet (Vapi web-call only) and Twilio stays parked — both remain the
client's call, not blocked on anything technical.

**Phase 8 (analytics dashboard + per-tenant admin) is done and live-verified —
see `plans/phase8.md`.** All nine migrations are applied to the live project and
Step 10's checklist passed against it: the five analytics views carry
`security_invoker=true` and return zero rows to the anon key while each tenant
JWT sees only its own row; **the acceptance criterion holds — a greeting edited
through `/admin` was served by the running app on the very next request, no
restart, no redeploy**; invalid edits 422 with per-field `loc` paths and a stale
`If-Match` 409s; the voice-consent gate 409s naming the exact `onboard_tenant`
command; **`0009`'s trigger fix is proven defused live** (an unrelated save on a
tenant that *has* a `voice_id` succeeds — see the gotcha below); removing a
service deletes the orphan row; `sync_tenants` refuses to stomp live config
without `--force` and `--export` round-trips semantically identical config; the
admin limiter 429s with `Retry-After`. The *deployment switch* — `ADMIN_ENABLED`
/ `ADMIN_AUTH_TOKEN` / `TENANT_SOURCE`, which must be set **together** or the
phantom-edit preflight crashes the boot in between — **is now set on Railway**
(done during Phase 9.1; confirmed 2026-08-08: production `/admin/api/session`
401s with `invalid or missing bearer token`, i.e. a real token is loaded, not
the unconfigured message, and production serves a tenant that exists only in
Supabase). Note the Railway `ADMIN_AUTH_TOKEN` and the local `.env` one are
different values; nothing requires them to match. Scope narrowed from plan §15's original
"avatar + analytics + admin"
by client decision — the video avatar moved to `plans/phase10.md` item 13, and a
Supabase-Auth per-tenant login mini-plan went in beside it as item 14.

- **The tenant read path can now genuinely be `TENANT_SOURCE=supabase`.**
  New `app/tenancy/supabase_repository.py::SupabaseTenantRepository` loads
  every tenant into an immutable snapshot **once at boot** (in `lifespan`,
  before `get_graph()`) plus a background refresh
  (`TENANT_SNAPSHOT_REFRESH_SECONDS`, default 300s) — never per-request I/O,
  since `TenantRepository.get()` is synchronous and every caller (graph
  nodes, every native tool, `resolve_tenant_id`) can't `await`. This is not
  new machinery so much as `JsonFileTenantRepository`'s exact caching
  pattern pointed at a different source. `content/tenants/*.json` is now
  **seed + degraded-mode fallback only** once this is on — never runtime
  truth in production. Still `"json"` by default (dev/test unaffected, zero
  test churn).
- **The reason this had to happen at all: the phantom edit.** An admin
  panel that edits config while `TENANT_SOURCE` stays `"json"` writes to
  Postgres via `sync_tenant()` and returns 200 — but the running app keeps
  reading the JSON files, so the receptionist never sees the change. Both
  halves work perfectly in isolation; nothing errors, nothing logs.
  `app/preflight.py` now refuses `ADMIN_ENABLED=true` with `TENANT_SOURCE=json`
  in production specifically to catch this.
- **The sync stomp — the mirror-image trap.** `scripts/sync_tenants.py`
  used to blindly upsert the whole JSON file over Supabase; once the admin
  panel can write there too, that silently reverts every panel edit. It now
  refuses to run against `TENANT_SOURCE=supabase` without `--force`, and
  gained `--export` to pull live config back down into the JSON files
  instead. `sync_tenant()` (`app/tenancy/sync.py`) also now **deletes**
  services/MCP servers the config no longer declares — it used to only ever
  upsert, so removing a service in the panel left an orphan row
  `check_availability` would keep offering forever.
- **Analytics reads never use the Supabase secret key.** `0008_analytics.sql`'s
  five views + one RPC (`tenant_metrics`) are all `security_invoker = true`
  and read through the *same* tenant-scoped JWT `SupabaseStore` already
  mints — deliberately, so a future logged-in tenant reading its own metrics
  runs the identical code path an operator's does. A `public` view without
  `security_invoker` runs with the *owner's* privileges and does **not**
  apply the underlying tables' RLS — `tests/test_migrations.py`'s lint is
  extended to fail any view missing it, since the original table-only lint
  wouldn't have caught this.
- **Admin auth fails *closed* — the one deliberate break with this file's
  own fail-open-when-unconfigured convention** (`app/channels/admin_auth.py`).
  Every other guard here (`require_chat_caller`, `require_vapi_secret`,
  `is_ops_caller`) treats an unset secret as "stay open, it's a dev box";
  `require_admin` 401s on every request when `ADMIN_AUTH_TOKEN` is unset,
  because the blast radius (every tenant's config, every transcript) is too
  large to default open. `ADMIN_ENABLED=false` (default) means the router
  isn't conditionally mounted at all — a router has no clean "un-include"
  against the one `app.main.app` object every test shares — instead
  `require_admin_enabled` 404s first, functionally identical to unmounted.
- **`AdminPrincipal` (`kind`, `tenant_ids`, `may_access`/`may_write`) is the
  whole "operator-only now, tenant login later" bet.** Every route depends
  on `require_admin`/`require_tenant_access`, never the raw token; the
  tenant id comes from the URL path, never the body; `_OPERATOR_ONLY_PATHS`
  (`app/tenancy/admin.py` — `tenant_id`, `status`, `phone_numbers`,
  `widget_keys`, `vapi`, `booking.event_type_id`, `voice.voice_id`,
  `mcp_servers`) ships now, inert, since every principal today is an
  operator. `plans/phase10.md` item 14 is the mini-plan for the real branch.
- **Whole-document `PUT`, shallow top-level merge — Pydantic is the entire
  validation layer.** `app/channels/admin.py::put_tenant` does `{**current,
  **payload}` at the top level only: submitting `{"greeting": "..."}`
  changes just that scalar, but submitting `{"voice": {"speed": 1.2}}`
  replaces the *whole* `voice` section, resetting any sibling field in it to
  `VoiceSettings`'s defaults. Deliberate, and matches how the admin UI
  actually submits sections (whole, never a sparse delta). No hand-written
  validation rule anywhere — `TenantConfig.model_validate`'s existing
  validators (`_calcom_tenants_declare_event_types`, `_unique_service_slugs`,
  `DayHours._close_after_open`, every `Field(gt=..., le=...)`, ...) are it;
  the route's only job is mapping `ValidationError.errors()` to a 422 whose
  `loc` tuples a UI attaches to inputs.
- **A real, pre-existing bug this phase's admin write path exposed:**
  `TenantConfig._real_timezone`'s validator called bare `ZoneInfo(value)`,
  and `zoneinfo.ZoneInfoNotFoundError` subclasses `KeyError`, which Pydantic
  does **not** catch and wrap into a `ValidationError` the way it does
  `ValueError`/`TypeError`/`AssertionError`. A bad timezone through any live
  API would have 500'd instead of 422ing — invisible until the admin write
  path became the first thing that actually exposed a bad-timezone input to
  a live caller. Fixed by catching and re-raising as `ValueError`.
- **The voice-consent trigger had an upsert blind spot — found before it
  ever shipped live, fixed in `0009_admin.sql`.** `0005_voice_consent.sql`'s
  trigger commented that it "only fires when voice_id is newly set or
  changed" — true for a plain `UPDATE`, false under
  `Prefer: resolution=merge-duplicates` (`INSERT ... ON CONFLICT DO UPDATE`),
  whose BEFORE INSERT pass sees `old = null` regardless of whether the
  voice_id actually changed. Any admin write to an unrelated field on a
  tenant with an existing cloned voice would have been rejected for "no
  voice_consents row" — invisible only because no tenant has ever been
  cloned. Fixed by comparing against a live self-select of the *currently
  stored* value instead of trusting `old`. `app/tenancy/admin.py::save_tenant`
  also pre-checks consent before writing (a clean 409 naming the exact
  `onboard_tenant` command) and maps a `P0001` trigger error the same way,
  covering the race between the two.
- **The credential-check-before-client-override bug, twice.**
  `SupabaseTenantRepository.refresh()` and `app/tenancy/admin.py::get_tenant_version`
  both originally checked `settings.supabase_url`/`supabase_secret_key`
  *before* checking whether a `client=` override was passed in — meaning an
  injected test client was unusable even though credentials were
  deliberately irrelevant to it. Both now check `owns_client and (not
  settings...)`, matching the pattern every other injectable provider in
  this codebase (`CalcomBookingProvider`, `TwilioNotifier`, `SupabaseStore`)
  already used.
- **A live-only bug offline tests structurally could not catch: two
  divergent `_admin_client()` builders.** `app/tenancy/admin.py` had its own
  copy of the Supabase client builder, missing the `Prefer:
  resolution=merge-duplicates,return=representation` header
  `app/tenancy/sync.py`'s version carries. `save_tenant()` passes its client
  into `sync_tenant(config, client=active)`, and `sync_tenant` only sets
  `Prefer` when building its *own* client — an injected one is used exactly
  as given (the same convention that lets tests inject bare headers). Net
  effect: every real admin-panel save silently downgraded from an upsert to
  a plain `INSERT`, producing a live `23505` duplicate-key 500 on the very
  first edit to an existing tenant. `mock_http`'s mock doesn't simulate
  PostgREST's `Prefer`-dependent upsert-vs-insert behaviour, so every
  offline test (both files inject their own client, bypassing either
  builder entirely) stayed green throughout — only a real request against a
  real database exposes this class of bug, which is the whole reason Step
  10 (live verification) exists rather than being skippable. Fixed by
  deleting the duplicate and importing `app/tenancy/sync.py`'s
  already-correct one; `tests/test_admin_write.py` now asserts on the real
  builder's headers directly (no mock in the loop) so this can't regress
  silently again.
- **`admin/` mirrors `widget/`'s conventions, but isn't an embed contract.**
  Preact + TypeScript, a committed `dist/` guarded by a `.buildhash`
  (`tests/test_admin_bundle.py` — a second artifact with the same "skip
  means not proof" caveat as the widget's own guard), no chart library, no
  routing library. Unlike `widget/`, it's a plain Vite SPA build (hashed
  asset filenames, not library mode) since nothing pastes a `<script>` tag
  pointing at it — served same-origin from `app/main.py`'s own
  `StaticFiles` mount, which must be the mount **and** the SPA catch-all
  route registered **after** `admin.router`, since `/admin/{path:path}`
  structurally matches `/admin/api/session` too (`{path:path}` captures
  slashes) and Starlette matches in registration order, not by specificity.
  `tests/test_api.py`'s route-ordering test is the actual proof, not an
  assumption. `StaticFiles(directory=...)` also raises **at mount time**
  (i.e. at boot) if the directory doesn't exist, unlike `/widget.js`'s
  deliberate 404-with-a-pointer — guarded with `if
  ADMIN_ASSETS_DIR.is_dir()`.
- **A genuine Windows-box-only build gotcha, same class as `uuid_utils`:**
  a fresh `npm install` in `admin/` resolves the newest `4.x` rollup, whose
  native `@rollup/rollup-win32-x64-msvc` binary is a file this Application
  Control policy hasn't trusted yet (`ERR_DLOPEN_FAILED` /
  *"An Application Control policy has blocked this file"*). `widget/`'s
  committed lockfile happens to pin the older, already-trusted
  `rollup@4.62.2` — `admin/package.json` pins `vite` to the same `5.4.21`
  and adds `"overrides": {"rollup": "4.62.2"}` for the same reason. See
  `admin/README.md`.

**Phase 9 Part A (Cal.com through MCP) is done and live-verified —
see `plans/phase9.md`.** `booking.provider: "mcp_calcom"` is a config flip
from `"calcom"` that reaches the same Cal.com account through its official
hosted MCP server (`https://mcp.cal.com`, OAuth 2.1) instead of the REST API,
with byte-identical conversational behaviour — the swap is at the provider
layer (`app/tools/booking/mcp_calcom.py::McpBookingProvider`), not the tool
tier, so `check_availability`/`book_job` stay the exact native tools they
always were; no tier-1 tool moved to MCP. `app/mcp/oauth.py` is the OAuth 2.1
client (PKCE + Dynamic Client Registration + headless refresh);
`scripts/authorize_calcom.py` is the one-time interactive grant per tenant.
The **Step A0 spike ran live against the real hosted server** (not simulated)
and both gates named in the plan are open: DCR is unauthenticated and
returns a public client with no secret, and `grant_types_supported` includes
`refresh_token` — see `app/mcp/oauth.py`'s module docstring for the full
recorded exchange.

**Live verification (2026-08-01) is done, against a real `hotel-mzv`-account
grant on a scratch tenant (`hotel-mzv-mcp-test`), not just offline tests:**
`authorize_calcom` completed a real interactive OAuth grant; a real
`check_availability` call through the widget path (`/chat/session` + `/chat`)
returned real Cal.com slots and rendered as a real `suggestions` event; a
real booking went through `create_booking` end to end (`book_job` →
`send_confirmation`, no `FALLBACK_LINE`); and that booking, pulled back from
Cal.com's own `/v2/bookings` API and compared directly against an equivalent
`"calcom"`-provider booking, matched on event type, duration, the
`caller-<digits>@example.com` placeholder-email pattern, and metadata shape
— **both previously-guessed tool schemas (`get_availability`,
`create_booking`) are now confirmed, not assumed.** `cancel_booking` /
`reschedule_booking` remain unverified (nothing calls them yet —
`plans/phase10.md` item 5). A warm-state `check_availability` p50 came back
effectively tied with the REST provider (~620ms both, comfortably inside the
§13 600–800ms budget) — the one-time first-call cost (session handshake +
OAuth token fetch, observed several seconds) is exactly what the per-tenant
session cache exists to amortize away. One real gap this session surfaced
and fixed: `app/main.py`'s `lifespan` closed pooled HTTP clients on shutdown
but had no equivalent for cached MCP sessions — `aclose_calcom_mcp_sessions()`
now runs alongside `close_shared_clients()`; without it, a process shutdown
left a live `streamablehttp_client`/`ClientSession` pair for the garbage
collector to tear down outside its owning task, observed live as
"attempted to exit cancel scope in a different task" / "generator is already
running" noise (harmless, but a real resource-cleanup gap, not cosmetic).

**Phase 9 Part B (bot lifecycle) is code-complete and offline-tested — see
`plans/phase9.md`.** An operator can now create, archive, restore and purge
bots entirely from `/admin` — `scripts/onboard_tenant.py` is no longer the
only creation path. `app/tenancy/models.py::TenantConfig.tenant_id` gained a
`^[a-z0-9][a-z0-9-]{1,47}$` validator (mirroring `McpServerConfig`'s tool-name
one) and `status` gained `"archived"`; `resolve_tenant_id`
(`app/tenancy/loader.py`) refuses an archived tenant on every channel via the
new `TenantArchivedError` (a `TenantNotFoundError` subclass, so every
existing `except TenantNotFoundError` handler already covers it with no code
change — `vapi_llm.py` needed one new `try/except` of its own since it never
had one at all before this). `app/tenancy/admin.py` gained `create_tenant`
(refuses a duplicate id, writes `"onboarding"` then the final status —
matching `onboard_tenant.py`'s ordering), `set_tenant_status` (archive/
restore, a pure status flip via `sync_tenant`, not `save_tenant` — no
version/consent checks apply), and `purge_tenant` (FK-ordered deletes,
refuses unless already archived, best-effort Vault/Vapi/JSON cleanup after).
`0010_lifecycle.sql` adds the status constraint and a `delete_tenant_secrets`
Vault RPC — deliberately **no** `grant delete ... to app_backend`; purge runs
on the Supabase secret key like every other admin write, and that role
already has `DELETE` via the project's own default-privilege grant (the
usual "trap" documented below, here working in purge's favor). Five new
bot templates live in `content/templates/*.json` (hotel, clinic, trades,
salon, restaurant). The admin UI (`admin/src/views/NewTenant.tsx`, plus a
Danger Zone at the bottom of `Config.tsx`) builds and serves correctly
(verified: TypeScript compiles clean, the bundle serves the new UI text over
HTTP) but has **not been visually clicked through in a real browser** — the
Chrome extension wasn't connected this session, so this is confirmed by
build + route tests (42 of them, `tests/test_admin_tenant_crud.py`), not by
eyes on the actual rendered page. Worth a real click-through before calling
Part B fully done. `_PURGE_TABLES` covers the current schema only
(`chat_messages` → `chat_sessions` → `escalations` → `messages` → `jobs` →
`calls` → `services` → `mcp_servers` → `voice_consents` → `tenants`) —
Part C's `knowledge_chunks`/`knowledge_documents` don't exist yet and will
need adding to the front of that list when they do — **done** as part of
Part C's own migration, see below.

**`0010_lifecycle.sql` is now live-verified (2026-08-02), not just
offline-tested.** It sat unapplied against the real Supabase project through
this whole write-up above — `tenants_status_check` still only allowed
`active`/`paused`/`onboarding`, so any real `set_tenant_status(...,
"archived")` call 400'd on the CHECK constraint, invisible until something
actually tried to archive a tenant against the live database. Caught doing
exactly that: an attempt to archive the `hotel-mzv-mcp-test` scratch tenant
(the Part A live-verification leftover, see `scripts/authorize_calcom.py`'s
section above) for cleanup. Applied via the same one-off `psycopg` /
`DATABASE_URL` approach Step 10 used for `0001`-`0009`; confirmed live
afterward (`tenants_status_check` now includes `'archived'`) — and then the
scratch tenant itself was actually archived and purged through the real
`set_tenant_status` → `purge_tenant` path, the first live proof either
function works end to end, not just against `mock_http`.

**Phase 9 Part C (per-bot RAG knowledge base) is code-complete and
offline-tested — see `plans/phase9.md`.** An operator can give any bot a
document corpus from `/admin`'s new Knowledge tab (paste text, upload a
file, or crawl a URL) that `search_knowledge` retrieves from mid-turn.

- **`search_knowledge` is the first *conditionally bound* native tool in
  this codebase.** Every other native tool (`check_availability`, `book_job`,
  `send_confirmation`, `escalate`, `is_emergency`) is bound to every tenant
  unconditionally; `native_tools_for` (`app/tools/registry.py`) — a function
  that has been a no-op pass-through since Phase 1 — now appends
  `search_knowledge` only when `tenant.knowledge.enabled` is true, gated a
  layer above by `settings.knowledge_enabled` (`KNOWLEDGE_ENABLED`, off by
  default). Correctness rests on the same guarantee MCP tools established in
  Phase 6: `reason` (binds) and the dynamic `tools` node (executes) both call
  this one function, so there is no second list to fall out of sync —
  `tests/test_knowledge_tool.py`'s real proof of this is a full graph turn
  that both binds and executes the tool successfully, not a static
  comparison of two lists (a static comparison can't actually distinguish
  "both sites agree" from "both sites happen to agree today").
- **Two independent switches, not one.** `KNOWLEDGE_ENABLED` gates the
  feature repo-wide (admin routes + whether the tool can ever be bound for
  anyone); a tenant's own `knowledge.enabled` (`KnowledgeSettings`,
  `app/tenancy/models.py`) turns it on for that tenant specifically. Both
  must be true.
- **Storage is Supabase-only, no dev-mode JSON equivalent.** Unlike every
  other piece of tenant content in this repo, knowledge documents/chunks
  have no `content/tenants/<id>.json` counterpart and no in-memory-only dev
  path beyond `InMemoryStore` (tests only) — `knowledge_source: "supabase"`
  is declared as a `Literal` with one value specifically so a future
  Qdrant/Pinecone swap is an obvious seam (`app/db/store.py::KnowledgeStore`)
  rather than a silent default no one notices.
- **`0011_knowledge.sql` is the first migration to grant `app_backend`
  direct CRUD on tenant-owned rows**, not just the RLS-scoped access every
  other table gets — documented at length in the migration itself as a
  deliberate, narrow exception: a tenant deleting its own uploaded document
  is ordinary tenant-scoped CRUD (still fully RLS-bounded), unlike
  `purge_tenant`'s cross-table admin action. `match_knowledge_chunks` is a
  `security invoker` SQL function (implicit — `language sql` functions are
  invoker by default, unlike the analytics views which needed it stated
  explicitly) taking no `tenant_id` parameter at all; isolation comes
  entirely from RLS on the two tables it joins, the same posture
  `get_tenant_secret`'s RPC established in Phase 4.
- **A real gap this step's own scope surfaced and fixed, not a hypothetical
  left for later:** `_PURGE_TABLES` (`app/tenancy/admin.py`) — Part B's own
  list, written before these two tables existed, with a comment
  anticipating exactly this — did not include `knowledge_chunks`/
  `knowledge_documents`. The FK actually does cascade from `tenants` (so a
  purge was never going to leave an orphaned row), but the per-table row
  counts `purge_tenant` returns and logs for audit purposes would have
  silently under-reported what a purge actually deleted. Fixed by adding
  both to the front of the tuple (children before parents, matching the
  existing convention); `tests/test_admin_tenant_crud.py`'s
  `test_deletes_in_fk_order` / `test_a_failed_table_delete_raises_and_stops`
  now assert the updated order.
- **Chunking is pure Python, no tokenizer dependency** — `app/rag/chunking.py`
  approximates token count as `len(text)//4`, prefers paragraph then sentence
  then word boundaries, and keeps ~15% overlap between consecutive chunks
  trimmed back to a word boundary. **Cosine similarity is pure Python too**
  (`app/db/memory_store.py::_cosine_similarity`) — no numpy in the dependency
  tree, so `InMemoryStore`'s search is a linear scan + sort, fine at test/dev
  scale, replaced by pgvector's HNSW index (`0011_knowledge.sql`) in
  production.
- **Ingestion runs off the request path.** `app/rag/ingest.py` schedules
  extraction → chunking → embedding → storage via `asyncio.create_task`
  (matching the chat-transcript-write pattern from Phase 5) for text/URL
  ingestion, and `asyncio.to_thread` specifically around the CPU-bound
  PDF/DOCX extraction step — this app is single-worker/single-replica
  (documented below), so a synchronous multi-second extraction on the event
  loop would stall every other tenant's live conversation, not just the one
  uploading.
- **`app/rag/crawl.py` resolves and re-validates the target IP, not just the
  hostname**, rejecting private/loopback/link-local/reserved/multicast
  addresses — re-checked after every redirect, since a same-origin-looking
  URL can 302 into `169.254.169.254` or a Docker-internal address. This is
  the same SSRF concern `plans/phase10.md` item 12 already named for
  tenant-submitted MCP URLs, addressed here for tenant-submitted crawl URLs
  first because Part C shipped first.
- **Re-indexing is scoped to URL-sourced documents only, on purpose.**
  Pasted text and uploaded files are never persisted past their chunks being
  embedded — there's no raw source to re-chunk from — so the admin route
  409s for text/file documents naming the limitation, rather than pretending
  to support something it can't actually do. Only a crawled URL can be
  freshly re-fetched from `source_ref`.
- **Embeddings are unverified against a live account** — same honesty
  caveat class as Part A's initially-guessed Cal.com MCP tool schemas
  (which later turned out correct once live-verified). `app/rag/embeddings.py`
  implements Gemini's `batchEmbedContents` request/response shape and
  per-request `outputDimensionality` truncation per its documented contract,
  reusing the same real `GOOGLE_API_BASE`
  (`https://generativelanguage.googleapis.com/v1beta`) `scripts/check_model.py`
  already hardcodes — but this repo has not yet made a real embedding call.
  A shape mismatch would surface as a loud `EmbeddingError` on every
  ingestion (mapped to a document's `status="failed"`), never a silent wrong
  answer — but "loud failure" is not the same as "verified correct," and a
  live pass (a real upload through `/admin`, confirming `status: "ready"`
  and a real `search_knowledge` retrieval end to end) is still owed before
  trusting this with a real client's documents.
- **58 tests offline** (19 in `test_knowledge_store.py`, 11 in
  `test_rag_chunking.py`, 14 in `test_rag_extract.py`, 11 in
  `test_knowledge_tool.py`, 3 more in `test_api.py`'s `/health` coverage)
  covering both `KnowledgeStore` implementations, chunking edge cases
  (unicode, oversized paragraphs,
  zero-overlap, an unsplittable oversized token), every `extract_text`
  branch including malformed-file error paths, conditional binding on both
  channels, and — the one the plan calls out by name — that bot A can never
  retrieve bot B's chunks, proven at both the store layer and through the
  tool directly.
- **The RAG pipeline is live-verified end to end (confirmed 2026-08-23), which
  supersedes an earlier note here that a live embedding call was "still owed".**
  `test-clinic` carries two real documents ingested through `/admin` on
  2026-08-03 — one pasted text (1 chunk) and one uploaded `.txt` (8 chunks) —
  both `status: "ready"`, `error: null`, and their chunks hold genuine
  **768-dimensional** Gemini embeddings, so `app/rag/embeddings.py`'s
  request/response shape is confirmed against the real API rather than assumed.
  Retrieval is proven too: a production chat turn asking "is parking free?"
  came back with the ingested text's own answer ("free for the first 90 minutes
  at the west garage… $4 per hour"), preceded by an `acknowledgement` event —
  i.e. `is_slow_tool` correctly treats `search_knowledge` as slow. **Still
  unproven, and the only gap left in Part C: a real crawl against a live URL**
  (`app/rag/crawl.py`'s SSRF guards have never met a real redirect).

**`0011_knowledge.sql` is now live-verified (2026-08-02)** — applied in the
same pass as `0010_lifecycle.sql` above, against the real Supabase project.
Confirmed directly against the live database, not just "the migration ran
without erroring": `knowledge_documents`/`knowledge_chunks` exist with RLS
both enabled and forced; `app_backend` holds exactly `select`/`insert`/
`update`/`delete` on both (and, checked specifically, **not** `anon`/
`authenticated` — the explicit revoke this migration's own header calls out
as non-boilerplate actually took); the HNSW index on `knowledge_chunks`
exists; `match_knowledge_chunks` and `delete_tenant_secrets` both exist as
functions; both `pg_cron` sweep jobs are scheduled. What's still **not**
live-verified: a real ingestion (paste/upload/crawl → embed → store) and a
real `search_knowledge` retrieval through the running app — the schema is
now real, the pipeline against it still isn't proven end to end.

**Phase 9.2 (deterministic flows, rich buttons, generic-template cards) is
code-complete and offline-tested — see `plans/phase9.2.md`. Not yet
live-verified.** The 9.2 slot was reassigned by client decision: the *voice
tester* 9.1 earmarked for it moves to **Phase 9.3**, unchanged in design
(`plans/phase9.1.md`'s preview section carries a renumbering note, and
`app/main.py::_resolve_test_mode` still mints-and-rejects `mode="voice"`,
now naming 9.3).

- **A real flow engine, not LLM re-entry.** `app/flows/` (resolver, render,
  cards) turns a `TenantConfig.flows` node — fixed `say` text plus button
  slugs — into `BrainEvent`s with **no model request at all**.
  `stream_turn` gained a `postback` parameter (`flow:<id>`, from
  `ChatRequest.postback`) and short-circuits into it *after* the
  draft-preview override resolves (so a "Preview draft" session navigates
  the draft's flows) and *before* the graph. This is the feature most
  tempted to live in a channel adapter; it deliberately doesn't
  (CLAUDE.md's own convention), which is what lets a flow turn inherit rate
  limiting, transcript persistence, the channel-enabled check and the draft
  override without reimplementing any of them.
- **Termination is a graph edge, not a prompt instruction.** `start_flow`
  (the model's way *into* a flow when someone types free text instead of
  clicking) returns a `kind: "flow"` artifact, and `app/brain/graph.py`'s
  new `_after_tools` conditional edge routes that to `END` instead of back
  to `reason`. The `tools → reason` edge had been unconditional since Phase
  1. This exists because "show exactly this text and these buttons, then
  STOP" is a request a model honours *most* of the time — the reference
  prompt that prompted this phase attempts it four separate times in
  capitals ("END OF TURN RULE", "STRICT TERMINATION RULE"). A scripted node
  that sometimes gets a chatty sentence bolted on is not deterministic in
  any useful sense.
- **Buttons and cards are model-authored and need NO configuration — this
  is the headline, and it reversed a Phase 9.1 invariant on purpose.**
  `offer_actions` originally took catalog `slugs`, which meant a bot could
  only ever offer buttons an operator had already typed into config; no
  prompt wording could produce one. The project's actual premise is the
  opposite ("the only input from my side should be an AI prompt"), so the
  tool now takes `{label, url}` / `{label, reply}` specs as well as
  `{slug}`, and `native_tools_for` binds it **and** `offer_cards`
  unconditionally on chat. `ui.buttons`/`ui.cards` are kill switches read
  *inside* the tools, not binding gates, so a tool schema can never vanish
  mid-conversation.
- **Losing the slug indirection is a real security trade-off, taken
  knowingly.** It was what guaranteed a URL from a poisoned knowledge chunk
  or a hostile tool result could never become a clickable `<a href>` on a
  *client's own* website. What replaces it is `app/flows/urls.py` — one
  shared validator, `http(s)` schemes only, plus an optional per-tenant
  `ui.allowed_hosts` (empty by default, since a bot that can only link
  where an operator pre-approved is also a bot that can't link to something
  useful it found). A button naming a catalog slug skips the allowlist:
  it constrains the model, never the operator. The widget validates nothing
  and assumes nothing — one validator beats two that can disagree.
- **The shared `${ui_rule}` prompt section is the other half.** Binding the
  tools is useless if the model isn't told they exist, and a prompt pasted
  in from another platform never mentions them. `_UI_RULE`
  (`app/brain/prompts/system.py`) is a fixed "How this chat looks" briefing
  — offer buttons instead of asking open questions, never paste a URL, use
  `reply` buttons for menus, use cards for lists with pictures — rendered
  into `content/system-prompt.md` via `${ui_rule}` *and* auto-appended to
  every override by `_augment`. Chat only: neither tool is bound on voice,
  so describing them there would invite a call to something that doesn't
  exist.
- **`ui.opening_turn` (on by default) exists because a model can't produce
  buttons without a turn to produce them in.** The greeting is static config
  text with no model involved, so a prompt-authored opening menu was
  impossible. When on, the widget runs one real turn as the panel opens and
  suppresses the static greeting bubble — matching how Botsify's first
  message actually works. Costs one LLM request per visitor who opens the
  widget, including those who never type, so `start_session` suppresses it
  whenever a configured `chat.menu_flow` exists (that renders instantly and
  free — there'd be nothing to buy).
- **One catalog, four render targets — still true, now as the *precision*
  path rather than the only one.** `TenantLink` gained `reply` and `flow`
  types (plus `value`/`flow` fields) and remains the single source of truth
  for anything an operator wants pinned exactly, resolved in one place
  (`app/flows/resolver.py::resolve_buttons`). `flow` buttons in particular
  cannot be model-authored by definition — a scripted node is something an
  operator declared.
- **`prompt_augmentation` exists because a pasted prompt has no
  `${links}`.** An operator pasting a script written for another platform
  gets a complete, well-written prompt containing none of the new
  placeholders — so the model would never learn its buttons exist, for
  exactly the bots most likely to have some. `auto_append` (the default)
  appends any section the *rendered* prompt is missing; `placeholder_only`
  never touches the text. Both ship, switchable per tenant, pending a
  client decision on which to keep — the admin AI Prompt tab shows a
  warning banner either way.
- **No migration.** `links`, `flows`, `cards` and `prompt_augmentation` all
  ride inside the `config` JSONB (outside `_TENANT_COLUMNS`,
  `app/tenancy/sync.py`), exactly as Phase 9.1's `links` note predicted —
  so `sync.py`, `supabase_repository.py` and the whole draft/deploy/version
  path needed zero changes.
- **A real pre-existing bug this phase surfaced and fixed:** `is_slow_tool`
  inverted its rule as "anything not in the fixed five `NATIVE_TOOLS` is
  slow" — correct for MCP tools (the case it was written for), wrong for
  every *conditional native* one. `offer_actions` had therefore been
  triggering a spoken "bear with me a second…" before an instant in-memory
  dict lookup since Phase 9.1, with its own docstring in `registry.py`
  asserting the opposite. Merely cosmetic in chat; on a flow node it would
  have prefixed a deterministic node's configured wording with a model-ish
  filler phrase — the exact thing the feature promises can't happen, which
  is how the test caught it. Fixed with a new `ALL_NATIVE_TOOLS` constant;
  `NATIVE_TOOLS` stays frozen at five so
  `test_critical_path_tools_are_all_native` keeps its meaning.
- **963 tests offline** (23 in `test_flows.py`, 11 in `test_flow_tools.py`,
  28 in `test_card_tools.py`, 34 in `test_action_tools.py`, plus
  `test_system_prompt.py`). The load-bearing ones: a flow turn makes
  **zero** LLM requests; a flow turn is visible to the *next* free-text turn
  (proven by disabling `_remember` and watching it fail, not by assuming);
  `start_flow` genuinely ends the graph; a bot with **no configuration at
  all** binds `offer_actions`/`offer_cards`, gets `${ui_rule}` in its
  prompt, and renders a model-composed button end to end through `/chat`;
  a `javascript:` URL and an off-allowlist host are both dropped while a
  catalog button survives; a voice-channel postback is ignored; a stale
  postback falls through to the model; and voice binds exactly the fixed
  five and nothing else.

**Deployed to Railway and live-verified in production (2026-08-07).** Pushed
to GitHub (`m-zainvazir/hotel-mzv`, **public** — see the botsify/ note in
.gitignore) which autodeploys. Confirmed against the production URL:
`/health` clean with `store: supabase` + `checkpointer: postgres`, `/readyz`
touches the real database, the new `/bot/{widget_key}` share page serves,
and a real chat turn emitted **`cards` + `actions`** — so model-authored
buttons and the card carousel work in production, not just locally.
`TENANT_SOURCE=supabase` is confirmed *empirically*: production serves
`playmouth2`, a tenant that exists only in Supabase and has no
`content/tenants/*.json` file at all. That closes Phase 9.1's last
deployment item.

**What is live-verified, and what still isn't:**

- ✅ **9.1**: migration 0012; draft → deploy → live on the next turn; the
  Versions tab end to end (revert changed the *running* bot's greeting on
  the next request, the Deployed badge moved, deleting a non-live version
  worked and deleting the deployed one 409'd — proven on a throwaway tenant
  that was then archived and purged); Test Agent + Preview draft links;
  `offer_actions` buttons; the Railway switch.
- ✅ **9.2**: card carousel, model-authored buttons/quick replies, the
  opening turn, the public share link.
- ✅ **The deterministic flow engine, live-verified 2026-08-07** against the
  real Supabase project with `checkpointer: "postgres"`, on a scratch tenant
  (`zz-flow-check`) since archived and purged. Each claim proven
  individually: `chat.menu_flow`'s buttons come back from the handshake (and
  correctly suppress `opening_turn`); a `flow:` postback renders the node's
  configured wording with its buttons in configured order at
  **`llm_requests: 0`**; the `aupdate_state` write-back survives real
  Postgres — a free-text turn in the same session repeated the flow's text
  **verbatim**, which is exactly what an in-memory-checkpointer test cannot
  demonstrate; `start_flow` routes free text into a flow at
  `llm_requests: 1` with nothing appended (a loop back to `reason` would
  have made it 2 plus a trailing sentence, so this is the graph edge
  working); a stale postback falls through to an ordinary model turn rather
  than dead-ending; and a postback naming another tenant's flow id does not
  cross over (playmouth2 answered from its own config).
- ✅ **`ui.allowed_hosts` live-verified** the same way: with
  `allowed_hosts: ["example.com"]` and a prompt instructing the model to
  offer both an on-list and an off-list URL, only the on-list button
  rendered, with a matching `rejected button url` WARNING from
  `app/flows/urls.py`.
- ✅ **Channel flags live-verified** both directions: `chat.enabled=false` →
  `/chat/session` AND `/bot/{key}` both 404; re-enabling restores 200 on the
  next deploy. (A first attempt appeared to show that re-enabling was
  impossible — that was the *test harness* mangling the default holding
  message's em-dash into a UTF-16 surrogate under Windows cp1252, which
  httpx then refused to encode. When driving this admin API from a shell on
  Windows, force `PYTHONIOENCODING=utf-8` and pass `encoding=` to every
  open() — otherwise a round-trip of any tenant config corrupts it.)
- ✅ **`escalate` live-verified on chat**: a "get me a human" turn emitted a
  `handoff` event carrying a real `escalation_id` + destination, and the
  `escalations` table recorded the row. The SMS half cannot fire — Twilio is
  deliberately off (`notifications.provider: "stub"`), a client decision,
  not a gap.

**Phase 9.1 and 9.2 are both complete and live-verified.** Open items are
quality/decision, not missing function:
- ✅ **The cross-tool-hop restatement is fixed** (Phase 9.3 Step 0 item 1) —
  in **two** parts, and the second one is the cure. `RepeatSuppressor` was
  rewritten to compare **per sentence** against every sentence spoken this
  turn (see the gotcha below). That was necessary but **measurably not
  sufficient**: six real production turns afterwards still restated on
  3/6, and capturing the event order showed why — the model spoke the
  answer, called `offer_actions` to render it as buttons, and the
  unconditional `tools → reason` edge handed it another turn, in which it
  restated. So `_after_tools` (`app/brain/graph.py`) now routes a **pure
  presentation hop** (`offer_actions`/`offer_cards` and nothing else, and
  only when the model already spoke in that message) to `END`, exactly as
  `start_flow` has since 9.2. Text-level suppression structurally cannot
  reach that shape — the rewording differs every time, and guessing wrong
  deletes the answer. **Do not "simplify" this back to an unconditional
  edge.**
- ⏸️ `prompt_augmentation` still ships both behaviours pending a decision —
  say "lock prompt augmentation to auto_append/placeholder_only".
- A `ListField` fix (every comma-separated field in the panel could only
  ever hold one item — the input re-derived its text from the parsed array
  each keystroke and ate the comma) is shipped but not yet clicked in a
  browser.
- Scratch tenants from 9.1/9.2 testing still live in production alongside the
  two real ones (`hotel-mzv`, `northside-plumbing`): `playmouth1`,
  `playmouth2`, `test-clinic`. Archive/purge through the Part B lifecycle
  path when done with them. (`new-cringe-1`, `flow-test` and `zz-flow-check`
  are already gone.)

**Phase 9.4 (Cal.com owns availability; Asia/Karachi everywhere) is
code-complete, offline-tested and live-verified — see `plans/phase9.4.md`.
Not yet deployed to Railway.** The problem it fixes: a bot's opening hours
were configured in two places that disagreed, and the panel rendered
working-looking controls for the one that had no effect. Now:

- **`BookingProvider.availability_schedule`** (non-abstract, defaults to
  `None`) is the new seam; `app/tools/booking/schedule.py` caches it per
  tenant and never raises. Both Cal.com providers read `GET /v2/schedules`;
  the stub reads the config grid, which is genuinely authoritative for it.
  `McpBookingProvider` delegates to the REST one **on purpose** — Cal.com's
  hosted MCP server exposes no schedule tool, and inferring hours from a
  `get_availability` sweep would report a fully-booked Tuesday as "closed
  Tuesdays". Consequence: an `mcp_calcom` tenant with an OAuth grant but no
  API key books fine and simply can't quote its hours.
- **The Config tab is conditional.** `GET /admin/api/tenants/{id}/calcom`
  computes `connected` (provider + resolvable event type + a credential —
  an OAuth grant via the new `has_grant()`, or an API key) and the panel
  either shows Cal.com's real schedule read-only or the editable grid. The
  status is computed, never stored: a `calcom_connected` config field would
  be a fourth place for this to drift.
- **`Asia/Karachi` is the default** (`TenantConfig.timezone`), on all five
  templates, on all five live bots, and on the Cal.com account — both its
  schedule (`1678330`) and its profile. The timezone field is a picker with a
  live "it's 21:14 there" preview instead of a free-text box.
- **New Bot takes a Cal.com event type ID.** Filled → `mcp_calcom`; blank →
  the stub with its editable grid. Templates still ship `"stub"` because a
  template declaring a Cal.com provider with no event type fails
  `_calcom_tenants_declare_event_types` at load.
- **Live-verified**: hotel-mzv answers "what time do you open?" with Cal.com's
  own `7:00 AM to 10:00 PM`, and returns real slots at `+05:00`.
- **`hotel-mzv` is now on `mcp_calcom`**, live-verified: hours over
  `get_default_schedule`, real slots, and a real booking pulled back from
  Cal.com's own `/v2/bookings` matching the REST provider's shape exactly
  (`uid hxHbVJdjuQurze`, 18:00 Asia/Karachi, event type 6446177). Getting
  there took two attempts — the first grant came back dead (the token
  endpoint minted tokens both `mcp.cal.com` and `api.cal.com` rejected),
  which is what exposed the `set_tenant_secret` cache bug below.
- **`mcp.cal.com` exposes 59 tools, not 4.** `session.list_tools()` (finally
  runnable once a working grant existed) lists a full schedule family
  (`get_default_schedule`, `get_schedules`, `create_schedule`, ...),
  `get_busy_times`, `get_connected_calendars`, `confirm_booking`, and a large
  org/team/routing surface. An earlier note in this phase claimed the server
  had no schedule tool — that was inferred from Cal.com's docs, not from the
  server, and it was wrong. **List the tools before assuming what's there.**

**Phase 9.3 (voice tester — browser mic → our own STT/LLM/TTS relay) is
code-complete, offline-tested and smoke-verified against a real running
server. Not deployed; never opened in a real browser.** See
`plans/phase9.3.md`. An operator now gets a **Test Voice** button beside Test
Agent in `/admin`; `mode: "voice"` test links, minted-and-rejected since 9.1,
work. New package `app/voice/` (protocol, audio, `stt/`, `tts/`, providers,
session) plus one route, `app/channels/voice_live.py`. 65 new tests, suite
1064 → 1129.

- **The server is a byte relay, not a media processor.** Raw `linear16`
  end to end — 16kHz in (Deepgram's format), 24kHz out (Cartesia's) — so
  `infra/Dockerfile` gained no ffmpeg/apt layer. Any resampling is the
  browser's, in an AudioWorklet.
- **Binary frames are audio, text frames are control** (`app/voice/protocol.py`
  is the only definition, shared by both ends). Every server message carries
  `turn`, and `state` is always sent *before* a turn's first audio frame:
  binary frames have no turn of their own and inherit the last one, which is
  what lets a client discard audio from a turn the user already cancelled.
- **Auth is the first frame, not `?token=`, and that was a live finding.**
  A browser can't set an `Authorization` header on a WebSocket, so the query
  string is the obvious answer — but uvicorn's access logger writes a
  socket's full path **with query string** (`get_path_with_query_string`),
  and `app/logging_config.py` propagates `uvicorn.access` into the app's own
  structured handler. A `?token=` would be copied into production logs on
  every connect. **The same check found a pre-existing leak: `/test/{token}`
  puts the token in the *path*, which has been logged at INFO since Phase 7**
  — `app/middleware.py::redacted_path` now rewrites it to `/test/<redacted>`.
  `/bot/{widget_key}` is deliberately untouched: a widget key is a public
  identifier a client pastes into their own HTML, not a secret.
- **The fake providers are the default, not test scaffolding.**
  `VOICE_STT_PROVIDER`/`VOICE_TTS_PROVIDER` default to `"fake"`, so a box
  with no Deepgram key still gets a tester with the real state machine, the
  real brain and real latency numbers — canned transcripts, silence of the
  right length. That is what let every step except the vendor adapters be
  verified while the phase's stated blocker (nobody has a Deepgram key) is
  still open. A provider *named* without its key fails the socket loudly
  rather than degrading to silence — an operator would read silence as the
  bot being broken.
- **The measurement is the deliverable, and it misses the §13 budget: p50
  1107ms / p95 2062ms first-audio, over three live turns.** Per the phase's
  own acceptance criterion that's a pass — the number is measured and
  explainable — and the explanation is the useful part: `first_audio −
  first_token` was 46/56/59ms, so **the relay costs ~50ms and the budget is
  spent almost entirely on the model's time-to-first-token** (1.0–2.0s,
  Gemini's public API, from Karachi, with the full system prompt). Running
  from the deployed region and a faster model are the levers; a real TTS leg
  will *add* to this. A cold first turn measured 17.8s — an MCP connect
  failure to an unreachable configured server plus the cold Cal.com
  schedule/OAuth path, neither of them the relay. Don't read a first-turn
  number as representative.
- **Spend caps shipped with the route, not after it** (`VOICE_MAX_SESSION_SECONDS`,
  `VOICE_MAX_TURNS_PER_SESSION`, `VOICE_IDLE_TIMEOUT_SECONDS`,
  `VOICE_SOCKETS_PER_MINUTE`, `VOICE_MAX_UTTERANCE_BYTES`). A metered
  per-minute endpoint behind a URL is the same spend hole `plans/phase10.md`
  item 13 flags for the avatar. The STT socket opens per *utterance* and
  closes at end of turn, so an idle connected tab bills nothing. Every cap
  closes with a `closing` message naming the reason — a session that goes
  silent at its limit is indistinguishable from a crash.
- **Nothing is persisted, and that's a decision, not an omission**
  (`plans/phase9.3.md` D7). Conversation memory already works via the
  checkpointer (thread id `voice:<uuid4>`); `chat_sessions`/`chat_messages`
  are the widget's and need a handshake this surface doesn't have; writing to
  `calls` would inflate every tenant's Phase 8 analytics with operator tests.
  A `voice_sessions` table earns its migration when voice stops being a
  tester — and should mirror `chat_sessions`, not `calls`.
- **Barge-in is scoped precisely**: cancelling a turn in flight is in (the
  `cancel` frame, plus taking the mic, both stop audio); *VAD-driven*
  barge-in is out. Push-to-talk makes "I want the floor" an explicit gesture,
  and the server can't tell a VAD-triggered cancel from a clicked one — so
  adding VAD later is a browser change only.
- **Both vendor legs are live-verified.** Cartesia returned 235KB / 4.9s of
  genuine speech (peak amplitude 32767, 100% non-silent, no `TtsError`),
  confirming `POST /tts/bytes` + `container: "raw"`. Deepgram was proven
  **without a microphone**, by a closed loop worth remembering as a
  technique: Cartesia synthesized a sentence *at the socket's own 16kHz
  input rate*, those frames were streamed into `/voice/live` in real time as
  a browser would, and Deepgram returned the sentence verbatim — so the
  connect query, the `Token` auth header, the `Results`/`Metadata` framing
  and the `CloseStream` flush are all confirmed. **A synthesizer is a
  microphone you can commit to a script.**
- **Measured legs, warm** (turn that also calls Cal.com): Deepgram
  finalization **299ms–1.0s** after end-of-speech, model + tool ~1.9s,
  Cartesia **~350ms**, relay ~50ms → first audio 2.6–3.3s. A turn with no
  tool call was ~1.3s. Three cross-continental legs from this box; only the
  ~50ms is ours.
- **Four fixes from the first real browser session, all of them things no
  test had reason to look for:**
  1. **Cartesia returns odd-length chunks** — 6 of 32 in a measured reply.
     PCM16 is two bytes a sample, so the trailing byte was shipped as its own
     frame, which `new Int16Array` refuses to decode (it requires an even
     byte length). Heard as crackle. `_speak` now carries the stray byte into
     the next chunk; live-checked at 671 frames, zero odd. **Never assume a
     streaming audio API chunks on sample boundaries.**
  2. **Taking the mic used to cancel a turn that was still `thinking`.** A
     stray tap during the "let me check the diary" gap threw away an answer
     that was ~1.7s away, and the session read as the bot ignoring the
     question — it was asked three times. Barge-in now cancels only while
     `speaking`: you can interrupt words you can hear, not silence. A real
     new utterance still supersedes the old turn, at `end_utterance`.
  3. **Typed input was never echoed back**, so a typed message vanished on
     send while speech appeared as "you: …". The server now emits a
     `transcript` for typed text too — one mechanism, not two that drift.
  4. **A cancelled turn now reports `interrupted`** in its metrics and says
     so in the UI. Silence where an answer should be is indistinguishable
     from a bug.
- **The mic became a switch, and the provider decides where sentences end
  (asked for after the first real browser session).** `mic_on`/`mic_off`
  replace push-to-talk: the STT stream stays open for the whole
  conversation, and Deepgram's own `endpointing` (700ms) + `utterance_end_ms`
  (1200ms) mark the end of each utterance, which `_flush_pending` turns into
  a turn. No browser VAD and no timer anywhere — a second opinion about the
  same audio, formed with less of it, is worse than the provider's.
  `start_utterance`/`end_utterance` still work as aliases.
  - **A mid-thought utterance is queued, never cancelled.** On an open mic a
    cough or an "umm" arrives as a real utterance; cancelling a `thinking`
    turn on one re-creates the exact "I had to ask twice" bug from the
    previous session. Barge-in still cancels while `speaking` (words you can
    hear, you can interrupt). Live-proven: two questions 2s apart both got
    answered, in order, `interrupted: False` on both — the same script
    cancelled the first answer before the fix.
  - **Endpointing is now inside the §13 measurement**, by construction: the
    clock starts when the speaker stops, and the provider waits
    `DEEPGRAM_ENDPOINTING_MS` before saying so. Lowering it feels snappier
    and starts cutting people off mid-thought; that trade is the setting.
  - **Caps were sized for a push-to-talk tester and had to grow**: session
    300s → 1800s, idle 60s → 300s, turns 30 → 100. An open mic holds a whole
    conversation, so the old ceilings landed mid-chat.
- **A message type added to `VoiceSession.handle` is inert until it is also
  in `ClientMessage.KNOWN`** (`app/voice/protocol.py`) — the route drops
  unknown types *before* the session sees them. `mic_on`/`mic_off` shipped
  broken for one live run this way: every offline test calls `handle()`
  directly and passed, while the real mic button sent a frame nothing was
  listening for, producing total silence with no error anywhere. Guarded now
  by `test_voice_live_socket.py::test_every_message_type_the_session_handles_survives_the_route`.
- **Two modes for what a pause means, because one was wrong for everyone.**
  `VOICE_UTTERANCE_MODE` (and a switch on the tester page): `instant` sends
  on every endpoint — snappy, and it splits anyone who thinks mid-sentence,
  so "I want to…" gets answered as its own question. `continuation` (the
  default) treats an endpoint as *probably* done and waits
  `VOICE_CONTINUATION_PAUSE_SECONDS` (1.5s), accumulating if more speech
  arrives. Reported from a real session as the first half of a sentence
  "disappearing".
  - **The countdown must be cancelled by the provider's VAD, not by a
    transcribed word.** The first attempt cancelled on incoming text and
    *still split live*: Deepgram needs about a second of speech before it
    emits anything, by which time the countdown had already fired.
    `vad_events=true` gives `SpeechStarted` the moment sound begins, which
    is the only signal early enough. Deferring on it is free when it turns
    out to be nothing — the countdown restarts at the next endpoint.
    Live-proven: "I want to" [0.8s] "book a room for tomorrow" is one turn
    with both finals under turn 1; it was two turns before.
  - Barge-in stays on *words*, not VAD: interrupting the bot should need
    speech, not a cough, and the bot now stops on the first word rather than
    at the end of the interrupting sentence.
- **Two rendering bugs the same session exposed, both of which made a
  working server look broken:**
  1. **An `error` event was written into the metrics element**, and metrics
     always arrive last — so a turn that died mid-answer overwrote its own
     explanation and rendered as a normal turn that simply stopped talking.
     That is the "stuck on *checking availability now*" report: the failure
     was transient (not reproducible in 3 live attempts afterwards) and left
     no trace anywhere, because the one place it was shown got painted over
     ~200ms later. Errors now have their own line per turn.
  2. **The transcript line replaced instead of accumulating.** One sentence
     can arrive as several finals; overwriting made the earlier halves
     vanish from the screen while the brain had heard all of them.
  `_run_turn` also logs a WARNING when a turn ends having spoken only its
  acknowledgement — the shape of exactly this failure, so the next one names
  itself.
- **The §13 clock starts at the endpoint, not at the turn.** Setting
  `_speech_started` after the continuation pause hid that pause from the
  number — reported latency was shorter than the silence the listener sat
  through, and `stt_final_ms` read `0ms` on every turn (visible in a real
  session's metrics line). It now starts when the provider says speech
  ended, so the pause counts against the budget it actually spends.
- **Still owed: a real browser.** No microphone has ever reached the page.
  The AudioWorklet, the `getUserMedia` permission flow and the playback
  scheduling are the least-tested code in this phase, and 9.1/9.2 shipped
  three UI bugs every test passed.

**Phase 9.5 (cancel + reschedule, and four-digit booking references) is
code-complete, offline-tested and live-verified against the real Cal.com
account.** `plans/phase10.md` item 5 — deferred three times since Phase 3 —
is done: `cancel_booking` and `reschedule_booking` are native tools bound
on **every** channel for **every** tenant, because a caller who can make a
booking and not move it has half a receptionist. The provider methods have
existed since Phase 3 with nothing exposing them.

- **References are derived, never stored** (`app/tools/booking/reference.py`),
  so switching them on needs no migration and no backfill. A reference is the
  job's position among that date's bookings in the order they were made:
  1000, 1001, ... restarting at 1000 each date, exactly as asked for. Two
  properties fall out of deriving rather than allocating, and both matter:
  two callers can never be handed the same number (an allocated counter can
  double-issue under a race; a position in an ordering cannot), and a
  cancelled booking keeps its place so cancelling 1001 never slides 1002
  onto a number its caller was never told.
- **A reference belongs to a date**, so rescheduling to another day issues a
  new one — `reschedule_booking` reads it out. The same four digits repeat
  across dates by design, so `find_by_reference` returns *all* matches and
  the tool asks which day rather than guessing.
- **On for every bot** (`booking.reference_ids`, default `True`) — shipped
  off-by-default for one session, then made universal by client decision.
  **The scheme is provider-independent by construction**, which is the part
  worth remembering: the number is the job's position among that date's rows
  in *our own* `jobs` table, never anything a calendar returns, so Cal.com,
  the stub and any future Calendly/Google provider behave identically. There
  is no "compatible booking service" subset to gate on, and the question of
  which providers support it does not arise. Live-confirmed across all five
  bots in Supabase (one `mcp_calcom`, four `stub`) — all `references=True`
  with no per-bot edit, since a config that never mentions the field
  inherits the default. Still a field, so a bot whose callers shouldn't hear
  one can opt out; the admin Config tab renders it as a checkbox.
  Cancel/reschedule are likewise universal and need no config: they identify
  a booking by reference, or by date+time, or by phone.
- **This could not have been done in the prompt**, which was the original
  suggestion. A model cannot count a date's existing bookings (no tool
  reports them), cannot persist the number→booking mapping across
  conversations, and two callers booking at once would be handed the same
  digits. The prompt does none of the work; the tool result carries the
  instruction ("READ THIS NUMBER OUT"), which is this codebase's existing
  pattern for telling the model what to do with a result.
- **Live-verified end to end** against the real account: book → reference
  1004 → cancel (confirmed `cancelled` via Cal.com's own `/v2/bookings`),
  and book → reference 1005 → reschedule → cancel, which is the path that
  exposed the stale-uid bug in the gotcha below.

**Phase 9.6 (plain config, Connections, REST API tools) is code-complete and offline-tested
— see `plans/phase9.6.md`. Not deployed; the live-bot migration is deliberately held until
it is.** The Config tab is Basics → Connections → Safety & handoff → Channels, with
everything else in a collapsed Advanced; greeting moved to the AI Prompt tab ("Opening
line", `TenantConfig.opening_line`), persona and hours left the panel for good.
- **No calendar is a state, not a simulation.** `booking.provider: "none"` binds no booking
  tool and tells the model to take details and `escalate`. `"stub"` survives only as the
  model default for old configs and tests — never offered in the panel.
- **REST API tools** (`app/external/rest.py`) are tier 2 beside MCP, and
  `app/external/__init__.py::external_tools_for` is the ONE place `reason` and the `tools`
  node get non-native tools from — the Phase 6 bind/execute lesson. Don't add a second list.
- **Secrets are write-only from the panel** (`PUT/DELETE /admin/api/tenants/{id}/secrets/
  {name}`); no route returns a value, and `calcom_mcp_*` names are refused.
- **Never write `provider: "none"` (or any new-shape field) into Supabase before the code that
  reads it is deployed** — production shares the database. `scripts/migrate_phase_9_6.py`
  is dry-run by default for exactly this reason.

## Gotchas learned the hard way
- **Every per-turn cache expires after 5 minutes, so `keep_warm_loop` (`app/brain/warmup.py`)
  refreshes every active bot ahead of its TTL. Don't remove it.** Without it, the first
  message after any pause reloads the MCP tool list and the Cal.com session synchronously
  in front of the reply. Measured on WhatsApp (2026-10-04): a "Hi" after a pause went from
  6.0s to 3.4s, and the first one after boot from 12.1s to 5.6s. Tests disable it via
  `KEEP_WARM_INTERVAL_SECONDS=0` in `tests/conftest.py`. It warms `KEEP_WARM_CONCURRENCY` (4) bots
  at a time, and a hung bot is skipped rather than holding up a round. Don't make it
  sequential again: a round then lasts as long as all the bots' warm-ups added together,
  and with enough slow MCP servers caches expire before they're renewed.
- **Measure latency on the deploy, not on this box.** Each checkpointer round trip is
  ~200–430ms from Karachi to us-east-1, and a turn makes several. The Gemini free tier
  varies 1–6s to first byte on *identical* requests. That isn't thinking time:
  `gemini-3.1-flash-lite` spends zero thinking tokens by default (`GOOGLE_THINKING_LEVEL`
  exists for models that don't). The free tier is also capped at 15 requests a minute per
  model, which is the platform's real throughput ceiling until billing is on.
- **An asyncio task cancelled before its first step never enters its own `try`, so its
  `finally` never runs.** Hit with keep-warm's delayed close of a retired Cal.com session:
  shutdown right after a swap would have leaked it. If a shutdown path cancels a task,
  hold the resource outside the task too (`_retiring` in `mcp_calcom.py`).
- **The model's own buttons beat `check_availability`'s slot chips, everywhere.**
  `stream_turn` holds a turn's `suggestions` to the end and drops them if `actions` were
  offered. Before this, every time was offered twice, on WhatsApp and in the widget.
- **Cal.com's `reschedule_booking` does not move a booking — it cancels the old one and
  creates a new one with a NEW uid.** `McpBookingProvider.reschedule` discarded the
  response, so `calendar_event_id` kept pointing at the cancelled original and the next
  cancel/reschedule for that job addressed a booking that no longer existed: a flat
  `Error 400: Cal.com API error (400)`, with nothing in the message to say why. Shipped in
  Phase 9 Part A and invisible until Phase 9.5 gave the model a `cancel_booking` tool —
  exactly the "unverified, nothing calls them yet" caveat CLAUDE.md carried for eighteen
  months of session time. Live-proven both ways: cancelling a *fresh* booking always
  worked (so the arguments were right all along), cancelling a *rescheduled* one 400'd
  until the new uid was persisted. A missing uid in the response keeps the old one and
  warns, rather than blanking the field — a stale id is recoverable, a missing one leaves
  the booking unreachable forever.
- **A booking reference lookup must never be able to fail a booking that already
  happened.** `book_job` derives the caller's four-digit reference *after* the calendar
  has accepted the booking; the store read for it timed out live (`SupabaseStoreError:
  Supabase request timed out: GET /jobs`), the exception escaped the tool, and a booking
  Cal.com had genuinely taken came back to the model as a failure it would have
  apologised for. `_safe_reference` swallows everything now. Anything computed after an
  irreversible side effect belongs inside a `try`.
- **`normalize_phone` hardcoded `+1` for any ten-digit number, on a product whose default
  timezone is `Asia/Karachi`.** A caller reading out `0333333333` was stored as
  `+10333333333` — silently, in the same config that says the business is in Pakistan, and
  nobody can ring it back. The leading `0` is a *national trunk prefix*, not part of the
  international number, so expanding it needs a country from somewhere: now
  `TenantConfig.dial_code`, falling back to a small timezone→code table
  (`app/tools/formatting.py::dial_code_for`). With no country known it returns `None`
  rather than inventing one — `+0333333333` isn't valid E.164 (numbers never start with
  zero) and a bare `+5551112222` claims country code 555. Three tests asserted the old US
  behaviour and were rewritten to pass `"+1"` explicitly; that they existed is why this
  shipped so long.
- **"Cal.com shows 7am–10pm but the bot says the earliest is 12:30" is two settings, not a
  bug.** `minimumBookingNotice: 120` on the event type means nothing inside two hours is
  bookable (at 10:30 the first slot really is 12:30), and `max_slots_returned: 3` means the
  bot reads out three of them. Opening *hours* and *bookable* slots are different things.
  The real defect was the sentence: "the earliest we have available today is 12:30, 1, or
  1:30" reads as "and nothing after", on a day with sixteen free slots — an operator
  compared it against the dashboard and concluded availability was broken. The tool result
  now appends "(N more free after these, through <last slot>. These are a SAMPLE…)".
  Check `minimumBookingNotice` on the Cal.com event type before suspecting the schedule.
  **Event type 6446177's notice was set to 0 (from 120) on 26 Sep 2026** by client
  decision — "it should be very precise with availability" — via
  `PATCH /v2/event-types/{id} {"minimumBookingNotice": 0}`, confirmed live: at 12:06 the
  earliest offered slot moved from 14:00 to 12:30, with 13:00/13:30 correctly absent
  because they are genuinely booked. This is an account setting, not repo config: it
  will not travel with a redeploy and is invisible to `git`.
- **`example.com` as the placeholder attendee email publishes a NULL MX, and Cal.com
  started enforcing that — every booking 400s with
  `email_domain_cannot_receive_mail`.** The setting's own comment justified it as IANA's
  "always-resolvable" domain, which is true of its A record and false of its mail:
  `MX 0 "."` is RFC 7505 for *this domain accepts no mail*. Not old breakage — August
  bookings on this account went through with `caller-…@example.com` and September ones
  don't, so the vendor tightened the check. Live-diagnosed from a real session where the
  bot said "our booking system is experiencing a technical issue" on every attempt.
  **Fix: set `BOOKING_PLACEHOLDER_EMAIL` to a real inbox** (used verbatim when a caller
  gives no email); the synthesized `caller-<digits>@<domain>` form remains for operators
  who own a catch-all domain whose MX resolves. Both providers now map that 400 to a
  `BookingError` naming the setting, because the generic "the calendar rejected that
  request" gave an operator nothing to act on while 100% of bookings failed. Verified by
  a real booking pulled back from Cal.com (`cBJhn1Hnzokps4gJy9PTJZ`, accepted).
  **A domain resolving is not a domain receiving mail — check MX, not A.**
- **A wrong guess at a Vault key name reads exactly like a missing credential.**
  Probing `calcom_oauth_refresh_token` returned `None` and nearly produced the confident
  conclusion "the OAuth grant is gone"; the real key is `calcom_mcp_refresh_token`
  (`app/mcp/oauth.py::REFRESH_TOKEN_KEY`) and the grant was fine all along. Read the
  constant before diagnosing an absent secret.
- **`ChannelDisabledError` subclasses `TenantNotFoundError`, so `except` ORDER is
  load-bearing.** The subclassing is deliberate and documented (every existing
  `except TenantNotFoundError` handler refuses cleanly with no code change — same trick as
  `TenantArchivedError`), but it means a handler that catches the general one *first*
  silently swallows the specific one. Hit while writing `app/channels/voice_live.py`: a
  tenant with `channels.voice.enabled = false` reported itself as **"unknown tenant"**,
  which sends an operator hunting for a bot that is right there in the panel. Caught by a
  test asserting on the reason text, not the status — worth remembering that asserting
  only "it was refused" would have passed.
- **A `TestClient` websocket left unclosed hangs the *next* test's teardown, not its own.**
  `client.websocket_connect(...).__enter__()` without the matching exit leaves the server
  task alive on the portal, and the failure surfaces as an unrelated test timing out with
  no output at all. Use a context manager (`tests/test_voice_live_socket.py::opened`), and
  when a socket test hangs, suspect the *previous* test first.
- **`/widget.js` must send `Cache-Control: no-cache`, never `immutable`.**
  It shipped as `public, max-age=31536000, immutable` from Phase 5 — the
  correct header for a content-hashed filename, and exactly wrong for this
  one. `/widget.js` *is* the frozen embed contract (widget/README.md), so
  the URL can never gain a hash: the path is fixed forever while the bytes
  change on every build. `immutable` tells a browser not to revalidate even
  on a normal reload, so a client site that loaded the widget once would
  serve that build for up to a year and any widget fix would reach nobody.
  The ETag (the build hash) was already correct and simply never used,
  because `immutable` means the conditional request is never sent. Found
  live: the Phase 9.2 card carousel appeared to "not render", with the
  server demonstrably emitting valid `cards` events and the built bundle
  demonstrably containing the component — the browser was running a
  months-old bundle. `no-cache` means "cache, but revalidate every time",
  so an unchanged bundle is a bodyless 304. Guarded by
  `test_api.py::test_the_widget_bundle_is_revalidated_never_cached_immutably`.
  Fixing the header is necessary but **not sufficient**: it does nothing for
  a copy already cached as `immutable`, which a browser will keep serving
  without asking. The Test Agent page therefore also renders
  `<script src="/widget.js?v={buildhash}">` (`app/main.py::_widget_build_id`)
  — a real client embed can't carry a query (the bare tag is the frozen
  contract) but that page is server-rendered on every load, so a changed
  bundle is a changed URL and an already-poisoned cache entry is bypassed.
- **Two debugging lessons from the above, both of which cost real time:**
  1. **"The UI doesn't show X" is not evidence the UI is wrong.** Server,
     SSE frame, stream parser, compiled event handler, render condition,
     component output and injected CSS were each verified correct in
     isolation before the actual cause was found. When every layer checks
     out, suspect what's *running* rather than what's *written*.
  2. **A request in the access log is not necessarily the user's.** A
     `GET /widget.js 200` was read as the browser fetching a fresh bundle
     when it was this session's own `curl`. The real signal was the
     *absence* of a request beside the page load. When reasoning from logs
     during a live debugging session, account for your own traffic first.
  A jsdom probe (mount the real `App`, mock `fetch` with a captured SSE
  body, drive the form) settles "is the widget code correct?" in one run
  without needing a browser at all — worth reaching for early next time.
- **A wrong return type in `admin/src/api.ts` silently disables the only
  guard that exists for the admin panel's wire contract.** Found live on the
  first real click-through of "New bot" (the one CLAUDE.md had flagged as
  owed since Phase 9 Part B): the bot was created correctly, then the panel
  navigated to `/tenants/undefined` and showed "no tenant config for
  'undefined'". `createTenant` was typed `Promise<TenantConfig>` — true when
  Part B wrote it, false once Phase 9.1 wrapped every lifecycle route in
  `_tenant_detail(...)` — so `created.tenant_id` compiled fine and was
  `undefined` at runtime. No Python test can see across the wire into
  TypeScript, and `tests/test_admin_tenant_crud.py` was *already* asserting
  the correct `response.json()["config"]` shape, so the server half was
  never wrong. **`tsc --noEmit` in `npm run build` is the regression guard
  for this whole class of bug, and an inaccurate annotation is what turns it
  off.** Verified by reintroducing the bug and watching the build fail with
  `Property 'tenant_id' does not exist on type 'TenantDetail'`. When a route's
  response shape changes, grep `admin/src/api.ts` for every function that
  returns it.
- **A flow turn bypasses LangGraph, so it must write itself back into the
  checkpointer.** `app/flows/render.py::_remember` calls `aupdate_state`
  with a `HumanMessage`/`AIMessage` pair after every scripted node. Omit it
  and *nothing fails* — no error, no log line; the model simply has amnesia
  about whatever the visitor clicked through, so "what were those options
  again?" gets answered from an empty transcript. It's the easiest line in
  the package to drop and the hardest consequence to notice, which is why
  `test_flows.py::test_the_flow_turn_is_visible_to_the_next_free_text_turn`
  exists and was verified to actually fail without it.
- **The `scripted` fixture calls `reset_graph()`, which throws away the
  in-memory checkpointer.** Any test spanning two turns that depends on
  conversation state must script *both* turns in one `scripted(...)` call —
  a second call between them silently wipes exactly the state under test
  and the failure looks like a product bug rather than a fixture artifact.
- **The boot-time tenant snapshot needs its own timeout, not `supabase_timeout_seconds`.**
  Found live during Phase 8 verification: `SupabaseTenantRepository.refresh()` shared the
  8s request-shaped budget, and a cold process — whose first HTTPS call pays DNS + TLS to
  `us-east-1` on top of the query — intermittently lost that race. The consequence is
  silent and in the worst direction: the app boots **fine**, serves every tenant from the
  baked-in `content/tenants/*.json` instead of Postgres, and keeps doing so until the next
  background refresh (`TENANT_SNAPSHOT_REFRESH_SECONDS`, 300s). On Railway that is every
  deploy, so a config edit made in `/admin` can look reverted for five minutes. Fixed with
  a dedicated `TENANT_SNAPSHOT_TIMEOUT_SECONDS` (20s) **plus one retry on a transport error
  only** — a 4xx/5xx is never retried, since a bad key or missing table can't be fixed by
  trying again and would just double the boot delay. The query itself takes ~0.4s warm;
  this is entirely about the cold first call. `/health`'s `problems[]` is the only signal
  when it does happen — the fallback is deliberately silent to the caller.
- **`str()` of an httpx timeout is the empty string.** The original snapshot failure logged
  `"failed wholesale: "` and named nothing, which is why the above took a live repro to
  diagnose at all. Log `type(exc).__name__` alongside `exc` anywhere an httpx error is
  caught and reported, not just `%s`.
- **Supabase's schema default privileges quietly re-grant everything in `public`.**
  `0008_analytics.sql`'s header says its views are granted "to app_backend ONLY — never to
  `authenticated`", and that is **not** what is live: `anon` and `authenticated` hold all
  privileges on all five analytics views, because the project has
  `ALTER DEFAULT PRIVILEGES ... GRANT ALL ON TABLES TO anon, authenticated, service_role`
  and every newly created view inherits it. `revoke ... from public` (which the migration
  does for the RPC) does **not** touch grants held by *named* roles. Isolation still holds
  — verified live, the anon key reads zero rows — but only because `security_invoker=true`
  pushes the base tables' RLS onto the caller. That means `security_invoker` is doing the
  work **alone**, not as one layer of two; drop it from a view and there is nothing behind
  it. Don't read the migration header as a description of the live grant state.
- **Groq leaks tool calls into text.** Llama 3.3 sometimes writes
  `<function=name>{...}</function>` into the reply, and sometimes emits a call malformed
  enough that Groq rejects the whole request. Both are handled in `app/brain/sanitize.py`
  and the retry in `app/brain/nodes/reason.py` — don't remove either without a replacement.
- **Tools read `tenant_id` from `RunnableConfig`, never from a model argument.** That's
  what stops the LLM crossing tenants; keep it that way when adding tools.
- **`reason` must use `astream`.** Switching to `ainvoke` silently kills token streaming
  and the latency budget with it.
- **There is deliberately no router node**, though plan §5 lists one. The model routes
  implicitly via tool choice; a separate classifier hop costs latency the §13 budget can't
  spare. Consequence: `state["intent"]` is only set by `emergency_check`. Don't add a
  router without a latency measurement justifying it.
- **`caller` and `booking_draft` are declared but unwritten.** Deliberate — see the note in
  `app/brain/state.py`. Populate them in Phase 3 when resuming a dropped call needs them.
- **Models restate their own acknowledgement after a tool returns**, usually truncated.
  Fine in text, jarring aloud, so `RepeatSuppressor` (`app/brain/sanitize.py`) drops it.
  Its first version compared only **the first sentence of the new segment against the
  whole previous segment concatenated**, and both halves of that were wrong — this is
  what kept the defect alive at ~1/3 of turns after the prompt fix took it down from
  ~4/5:
  - *Targets must be individual sentences.* A restatement of one sentence scored poorly
    against the concatenation of all of them, so the similarity test never fired. This
    was the dominant live failure, and it got worse the more the model said before
    calling a tool.
  - *Every sentence of the new segment must be checked.* The echo routinely lands behind
    a short opener ("Sure. I can check with a bookseller…"), which a first-sentence-only
    check structurally cannot see no matter how good the comparison is.

  Lowering the threshold to 0.7 to catch reworded restatements needs three guards, or it
  eats real content — **"I've booked that for you" scores 0.85 against "I can book that
  for you"**, and that is the one sentence a caller must not miss:
  1. a truncation of something already said is dropped unconditionally (it contains
     nothing new by definition);
  2. anything introducing a **novel content word** is kept — "…for **Wednesday** too" is
     a new request, not an echo. This also protects most tense changes for free
     ("sent" ∉ "send");
  3. anything **reporting completion** (`i've|we've <verb>`, "all set", "is confirmed")
     is never dropped on similarity alone. `we've got` is excluded — inventory-speak,
     not completion.

  Still fails *safe*: when unsure it speaks. **Known limitation, deliberate:** a reworded
  restatement is only caught when enough of the sentence arrives to compare, because the
  fast path releases text the moment it can't be a prefix of anything — holding every
  sentence to its boundary would spend the §13 latency budget on every turn to fix a
  fraction of one.
- **The restatement users actually see is a *graph* problem, not a text one — don't try to
  solve it in `sanitize.py`.** Rewriting `RepeatSuppressor` (above) was necessary and
  measurably insufficient: 3 of 6 real production turns still restated afterwards.
  Capturing the event order is what settled it — `acknowledgement` → `check_availability`
  → the answer → `offer_actions` → **the answer again, reworded**. The second paragraph
  exists because `tools → reason` gave the model a turn after a tool whose only output is
  *the words it just spoke, as buttons*. No similarity threshold can separate "already
  said this" from "adding detail" there without guessing, and guessing wrong deletes the
  answer. `_after_tools` ends the turn instead, guarded twice: the hop must be **only**
  presentation tools (it counts tool *results*, not artifacts — `book_job` carries no
  artifact and an artifact-only walk would miss it entirely), and the model must already
  have spoken in that message, or a turn could end as buttons with no words.
- **Tool events must never reach `delta.content`** on the voice channel, or the caller hears
  raw tool output read aloud. Only `token` / `acknowledgement` become audio.
- **Voice thread id is the Vapi call id**, and history is reseeded from Vapi's transcript
  *only* when the thread is cold (`thread_is_cold`). Vapi resends everything each turn;
  seeding a warm thread duplicates the whole conversation.
- **Vapi's request body contains the tenant's Twilio credentials.** Log or persist it only
  via `vapi_schema.redacted()`.
- **Two endpoints, two auth paths, one secret.** `server.secret` only authenticates webhooks
  to `server.url`; the custom-LLM endpoint is `model.url` and needs `model.headers`
  (verified: Vapi accepts and persists it). Miss the header and the caller hears the
  greeting, then silence, while every turn 401s — a horrible thing to debug from a phone.
  `build_assistant_payload` sets both from `VAPI_WEBHOOK_SECRET`.
- **All Vapi wire-format assumptions live in `app/channels/vapi_schema.py`.** Field names
  were verified against Vapi's own reference implementation (VapiAI/example-custom-llm).
  If their payload changes, that file plus the header constants are the only edit needed.
- **Once a tenant is on `booking.provider: "calcom"`/`"mcp_calcom"`, Cal.com — not the
  tenant config — owns availability. Phase 9.4 made that structural rather than a
  convention someone has to remember.** `booking.hours`/`lead_time_hours`/
  `slot_granularity_minutes` are not "prompt copy only" any more; they are ignored
  outright for such a tenant. `_config_hours` (`app/brain/prompts/system.py`) returns
  the grid **only** for `provider == "stub"`, and the admin panel doesn't render those
  three fields at all when the Cal.com connection is live (`GET
  /admin/api/tenants/{id}/calcom`). The previous state — real, working-looking inputs
  under a caveat sentence — did not stop the confusion, which is why the inputs went
  away instead of gaining a stronger warning. `horizon_days` (query window) and
  `max_slots_returned` (how many options to read out) stay editable on every provider:
  Cal.com has no opinion on either.
  The hours the bot **quotes** now come from `GET /v2/schedules` via
  `BookingProvider.availability_schedule` + `app/tools/booking/schedule.py` (cached,
  fingerprinted on provider/event-type/timezone so a config edit invalidates
  immediately, and never raises — a calendar outage costs the prompt its hours line,
  never the turn). With no source at all the prompt says so and tells the model to quote
  `check_availability`; the old code rendered an empty grid as "Mon closed, Tue
  closed, …" and the bot cheerfully told callers it never opens.
  The Cal.com **schedule tz** governs availability and the **account profile tz** governs
  how the dashboard displays bookings — two settings, both of which must match the
  *tenant's* timezone, or the calendar shows a different clock (and possibly day) than the
  receptionist speaks. Verified live twice: once as the bug (a Karachi account displayed a
  New-York 8pm booking as next-day 5am) and once as the fix (Phase 9.4 moved both to
  `Asia/Karachi` via `PATCH /v2/schedules/{id}` + `PATCH /v2/me`). `timezone_matches` on
  the status route surfaces drift in the schedule half; the profile half is only visible
  in Cal.com itself.
- **Cal.com's Cloudflare 403s a bare `Python-urllib` User-Agent** (`error code 1010`),
  which looks exactly like an auth failure. httpx's default UA passes, so the app has
  never hit this — it only bites one-off scripts against `api.cal.com`.
- **`set_tenant_secret` must invalidate the read cache, and that is a correctness
  requirement, not hygiene.** `get_tenant_secret` caches for `secret_cache_ttl_seconds`
  (300s). **Cal.com rotates the OAuth refresh token on every single refresh** and
  invalidates the previous one immediately; `access_token_for` persists the new value, so
  without the invalidation the same process keeps handing out the spent one for up to five
  minutes. Presenting a spent refresh token is the textbook replay signature (RFC 6819
  §5.2.2.3) and an authorization server may respond by revoking the entire grant.
  Observed live on `hotel-mzv`: the token endpoint kept returning 200 with a real
  `expires_in` while every token it issued was rejected as `invalid_token` by **both**
  `mcp.cal.com` and `api.cal.com` — a grant that looks alive from the token endpoint and
  is dead everywhere else. Guarded by
  `test_tenant_secrets.py::test_a_write_invalidates_the_read_cache`, verified to fail
  without the fix.
- **`app/brain/__init__.py`'s re-exports are lazy (PEP 562) and must stay that way.**
  Importing them eagerly meant touching *any* leaf of `app.brain` compiled the whole
  graph, which closed two import cycles: `app.tools` → registry → action_tools →
  `app.flows` → `app.flows.render` → `app.brain.events` → `app.brain.graph` →
  `app.brain.nodes.reason` → back into a half-initialized `app.tools.registry`, and the
  same loop via `app.brain.runner` → `app.flows.render`. `app/flows/render.py` wants one
  dataclass out of `app.brain.events`; it shouldn't need a compiled graph to get it.
  **Nothing imports `from app.brain import ...`**, so the re-exports were pure cost.
  Invisible for months because the app, every `app.main`-importing script and the whole
  test suite resolve the graph early enough that the loop is already closed — it took
  `scripts/authorize_calcom.py` (which legitimately imports only `app.tenancy.secrets`)
  to surface it. `tests/test_import_cycles.py` guards this **from a subprocess**, since
  module state is process-global and any earlier import in the same interpreter hides it.
- **`_schedule_from_calcom` must handle four wrappers, and getting it wrong is silent.**
  REST `GET /v2/schedules` returns a **list**; MCP `get_default_schedule` returns a
  **single dict** (its `{"status","data"}` envelope already stripped by `_call_tool`'s
  `_unwrap_envelope`). One mapper serves both. When it shipped understanding only the
  list, the admin panel said "Cal.com didn't return a schedule" and **nothing logged** —
  this layer is deliberately built to degrade quietly so a calendar outage can't kill a
  turn, and the price is that a mapping bug degrades just as quietly. Only a live check
  finds this class of bug.
- **A frozen `Business hours:` line in a saved override silently defeats the whole
  Cal.com hours chain.** `_with_live_hours` (`app/brain/prompts/system.py`) is the exact
  sibling of `_with_live_time` and exists for the same reason, found the same way, on the
  same tenant: `hotel-mzv`'s stored `system_prompt_override` contained
  `Business hours: Mon 07:00-22:00, ...` as literal text with no `${business_hours}` left
  in it. Cal.com → provider → cache → prompt all resolved perfectly and delivered the
  answer to a placeholder that no longer existed. Live symptom: hours edited in Cal.com,
  the admin panel showing the new ones, and the bot reciting the old ones even when asked
  day by day. **Any placeholder the AI Prompt tab pre-fills can freeze this way** — fixing
  the editor stops new prompts freezing but can never help the ones already saved, so the
  repair belongs at render time. It only rewrites when a live value exists (a hand-written
  hours line beats deleting it) and appends nothing when absent (silence about hours isn't
  wrong, unlike silence about the date).
- **A 401 on the MCP *handshake* must drop the cached access token, not just a 401 on a
  tool call.** The handshake carries the Authorization header, so a stale token fails
  there first. `_call_tool` had always invalidated; `_get_session` did not, so one bad
  token poisoned every request for the rest of its ~1h cache life — and re-authorizing the
  tenant didn't help, because nothing dropped the cached token. Observed in production:
  `check_availability` returned nothing at all while a freshly authorized grant
  demonstrably worked. Detecting it needs `_connect_failure_is_auth` to *walk into* the
  exception: the mcp SDK opens its transport in an anyio task group, so the
  `httpx.HTTPStatusError: 401` arrives inside an `ExceptionGroup` whose own `str()`
  mentions neither the status nor the URL.
- **A Cal.com grant shared by two processes is a rotation race by construction.** Cal.com
  rotates the refresh token on every refresh and kills the previous one, so a dev box and
  Railway serving the same tenant will each spend the other's token. `access_token_for`
  now treats a failed refresh as "maybe I lost the race": drop the cached secret, re-read
  Vault (where the winner already persisted the new token) and retry once. If the stored
  value is unchanged the grant really is dead and it raises without a second request.
  Note this is *recovery*, not prevention — the underlying design (one grant, many
  processes) still races; it just heals now. **It doesn't always heal:** hotel-mzv's grant
  died on 2026-10-04 (`invalid_grant` on the token stored in Vault, no race retry). A
  profiling script and the local server had both used it that day. Don't point a second
  process (script, probe, load test) at a live `mcp_calcom` bot. Profile a stub-provider
  bot instead.
- **A stored Cal.com grant proves nothing until a real tool call goes through it.**
  `scripts/authorize_calcom.py::_verify_grant` deliberately exercises the *headless*
  refresh path (not the code exchange's own access token — the exchange looked perfect in
  the failure above) and opens a live `initialize`. Without it, a dead grant first surfaces
  as `BookingError("could not reach the calendar")` on a real booking attempt, which reads
  as a network problem and sends you looking in the wrong place entirely. Don't remove the
  verification to make the script faster.
- **`app/tools/booking/schedule.py` cannot be imported at module scope from
  `app/brain/nodes/reason.py`.** `app/tools/__init__.py` pulls in the whole tool
  registry, which reaches back through `app.flows` → `app.brain` → `app.brain.nodes` →
  this module. The long-standing `from app.tools.registry import native_tools_for`
  survives only because it resolves after that cycle unwinds; a second tools import that
  ruff sorts *above* it does not. It's a function-level import with a comment saying so
  — don't "tidy" it to the top.
- **`parse_iso` reads a datetime as the tenant's LOCAL wall clock and discards any
  offset/'Z'** (`app/tools/formatting.py`). This is deliberate and load-bearing: the
  LLM routinely encodes a local date as UTC midnight (`2026-08-01T00:00:00Z` for
  "Saturday"), and a naive UTC→local conversion shifts that back across midnight to the
  previous evening — the bot then offers and books the wrong day. Both tool inputs
  (`earliest_iso`, `slot_start_iso`) are local caller intent, and `slot_start_iso` is
  copied from `check_availability`'s already-local output, so discarding the offset is a
  no-op on the happy path and a correction when the model mis-encodes. Don't "fix" it to
  honour the offset. Guarded by `test_native_tools.py::test_iso_wall_clock_is_always_read_as_local...`.
- **`check_availability`'s `earliest_iso` is "the time the caller wants", not a hard
  floor.** The tool floors the provider query at the START of that day, pulls a wide
  candidate set (`_CANDIDATE_LIMIT`), and returns the `max_slots_returned` slots
  *nearest* the requested time in either direction (`app/tools/booking_tools.py`). That's
  what lets "anything late / midnight?" surface the day's LAST slots (e.g. 9:30pm) rather
  than only the first ones after opening — the old earliest-after-floor behaviour could
  only ever answer "too early", never "too late". Consequence: a request like "after 3pm"
  can include a 2:30pm slot (nearest, same day) — acceptable for a receptionist and far
  better than hiding late availability. It never crosses to a prior day (the floor is the
  requested day's midnight, clamped to now). Guarded by
  `test_native_tools.py::test_a_late_request_offers_the_nearest_evening_slots...`.
- **`escalate` and `check_availability` are both `content_and_artifact` tools**, not
  plain string-returning ones — `escalate` returns `(text, {"kind": "handoff",
  "transfer": bool, ...})`, `check_availability` (Phase 5) returns `(text, {"kind":
  "slots", "service": ..., "slots": [...]})`. A bare `.ainvoke({...})` still gets a
  plain string back either way (verified on langchain-core 1.5.0), so this is
  transparent to anything calling either tool directly; the artifact only matters to
  `app/brain/runner.py`, which turns `"handoff"` into `BrainEvent("handoff")` and
  `"slots"` into `BrainEvent("suggestions")` (widget quick-reply chips) without either
  tool ever knowing a channel or a UI exists. Don't switch either back to a bare string
  return without moving that reading somewhere else first.
- **`handoff` fires on every channel now (Phase 5), not just when a live transfer is
  possible.** `_handoff_artifact` (`app/brain/runner.py`) used to filter out anything
  with `artifact["transfer"]` falsy, which meant `channel="chat"` could *never* emit one
  — `SmsCallbackEscalator.can_transfer` is always `False`. It now emits unconditionally,
  carrying `transfer: bool` in `data`; **the decision to actually issue a Vapi
  `transferCall` frame moved to `app/channels/vapi_llm.py`**, which checks
  `event.data["transfer"]` before buffering one. Chat gets the same `handoff` event and
  renders a `tel:` link (`widget/src/App.tsx`) instead of doing anything with it.
- **`get_escalator(tenant, channel)` takes the channel.** Voice gets a
  `WarmTransferEscalator` by default (opt out per-tenant with
  `emergency.allow_warm_transfer: false`); chat always gets `SmsCallbackEscalator`. Vapi
  refuses to transfer to a number the assistant didn't declare at provisioning time — a
  changed `emergency.escalation_phone` needs `provision_vapi` re-run, or the "warm
  transfer" silently no-ops while the caller hears "transferring you now."
- **The `transferCall` SSE frame is emitted after all spoken content, not when the tool
  returns.** Vapi acts on it immediately, so sending it early would cut the caller off
  mid-sentence — the buffering in `vapi_llm._sse_chunks` is what makes it a *warm*
  transfer. `openai_compat.py` stays vendor-neutral; the frame shape lives in
  `vapi_schema.py` instead.
- **`/chat`'s tenancy comes from a verified widget session token, never the request
  body — on the public path.** `require_chat_caller` (`app/channels/security.py`) tries
  the presented bearer as a widget token first (self-verifying HMAC, safe to attempt on
  anything); only when that fails does it fall through to the shared `API_AUTH_TOKEN`
  bearer, which *is* body-driven (that's the trusted, server-to-server path — `chat_cli`,
  tests). A widget caller's `tenant_id`/`widget_key` in the body is silently ignored.
  Same invariant voice has always had, finally enforced on chat too.
- **The chat widget's `<script>` tag is a frozen contract, its bundle is not.** Once a
  client site has `<script src="…widget.js" data-widget-key="…">` pasted in, that tag
  (and the `/chat/session` → `/chat` wire protocol behind it) can never change without
  breaking every existing embed — but the bundle it points at, and everything inside
  `widget/src/`, is freely rewritable. See `widget/README.md`.
- **`public.messages` is outbound SMS, not chat transcripts** — despite plan §6b listing
  it as "chat transcripts", that table has always been `OutboundMessage`
  (confirmations/reminders/alerts). The Phase 5 tables are `chat_sessions` /
  `chat_messages` (`0006_chat.sql`), a completely separate `ChatLog` protocol
  (`app/db/store.py`). Don't confuse the two when reading old plan text against the
  schema.
- **Chat transcript persistence is widget-only, not trusted-path.** `app/channels/
  chat.py` only writes `ChatMessage` rows when `require_chat_caller` returns
  `mode="widget"` — a `ChatSession` row is guaranteed to exist (created at the
  handshake) before any message can reference it by `session_id`, a guarantee the
  trusted/server-to-server path has no equivalent step for. Writes are backgrounded
  (`asyncio.create_task`, drained before the SSE generator closes) and wrapped so a
  store failure can never break a live stream — confirmed against a real, mid-outage
  Supabase table (see "Next" above), not just mocked.
- **`widget/scripts/buildhash.mjs`'s relative paths are relative to `widget/`, not the
  repo root** (`src/App.tsx`, not `widget/src/App.tsx`) — `tests/test_widget_bundle.py`
  mirrors that exactly, since the hash only matches if both sides agree on the path
  convention. It also sorts those paths as **strings**, not as `pathlib.Path` objects —
  Windows `Path` comparison is case-insensitive (matching the filesystem), so it and
  Node's case-sensitive `Array.sort()` disagreed on `api.ts` vs `App.tsx` ordering and
  produced two different digests over the identical byte stream until this was fixed.
  Sort the path *string* on both sides, always.
- **The Supavisor pooler, session mode, port 5432 — never the direct host, never 6543.**
  `db.<ref>.supabase.co` has resolved to IPv6-only since Jan 2024 and most hosting has no
  IPv6 egress (connection just times out, reads like a firewall issue). Port 6543
  (transaction mode) doesn't support prepared statements and `AsyncPostgresSaver` dies on
  it with `DuplicatePreparedStatementError` — use the `aws-0-<region>.pooler.supabase.com:5432`
  host from Settings → Database → Connection string → **Session pooler** tab.
- **`psycopg`'s async mode cannot run on Windows' default `ProactorEventLoop`.** Only
  `SelectorEventLoop` works. Linux (the deploy target) is unaffected. **The fix is a
  monkeypatch, not an `asyncio.set_event_loop_policy()` call** — that was tried first and
  is silently inert: uvicorn's own `Server.run()` (`uvicorn/server.py`) calls
  `asyncio.run(coro, loop_factory=self.config.get_loop_factory())`, and passing an explicit
  `loop_factory` makes `asyncio.run`/`asyncio.Runner` build the loop directly, **never
  consulting the event-loop policy at all**. On win32, `uvicorn.loops.asyncio.asyncio_loop_factory`
  hardcodes `ProactorEventLoop` unless uvicorn is a `--reload`/multi-worker subprocess — so
  the *documented* workaround (always run with `--reload`) happened to dodge the bug for an
  unrelated reason (`use_subprocess=True` flips that branch), not because of the policy call.
  Confirmed live: plain `uvicorn app.main:app` with no `--reload` stalled 30s on a
  `psycopg_pool.PoolTimeout`, silently fell back to `InMemorySaver`, and then spammed
  "Psycopg cannot use the 'ProactorEventLoop'" warnings forever after — meaning the durable
  Postgres checkpointer was **never actually connecting** on this box before this fix,
  regardless of `--reload`. `app/main.py` now patches
  `uvicorn.loops.asyncio.asyncio_loop_factory` directly (guarded by `sys.platform ==
  "win32"`) so it always returns `SelectorEventLoop`, no matter how uvicorn is launched —
  see that file's comment for the full trace. A standalone script that never goes through
  uvicorn's `Server.run()` (a bare `asyncio.run(main())`, no `loop_factory`) is unaffected by
  any of this and still needs its own `asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())`
  call, since plain `asyncio.run()` *does* still consult the policy.
- **Windows can't have both a Postgres checkpointer and MCP `stdio` at the same time.**
  Forcing `SelectorEventLoop` (above) fixes `psycopg`, but Windows' asyncio subprocess
  support (`create_subprocess_exec`, which `MCP_ALLOW_STDIO=true` would need) only works
  under `ProactorEventLoop` — never `SelectorEventLoop`. This is a genuine either/or on
  Windows, not a bug to chase further; Postgres durability wins the trade since it's the one
  already in active use, and `MCP_ALLOW_STDIO` defaults off anyway. Linux has no such
  conflict — plain `SelectorEventLoop` supports subprocesses there too.
- **Checkpoint tables must land in the `langgraph` Postgres schema, never `public`.**
  `AsyncPostgresSaver.setup()` creates unqualified `checkpoints` / `checkpoint_blobs` /
  `checkpoint_writes` tables in whatever schema is first on `search_path` —
  `app/db/checkpointer.py` sets `options=-c search_path=langgraph` on the connection pool for
  exactly this reason. PostgREST exposes every table in `public`; get this wrong and every
  conversation transcript is readable over the REST API with the anon key, silently, since
  nothing errors.
- **Checkpointer isolation is by thread-id prefix, not RLS.** The checkpointer connects with
  the database's own Postgres role via `DATABASE_URL` (the wire protocol, not PostgREST), so
  the JWT/RLS machinery in `app/db/auth.py` + `0002_rls.sql` doesn't cover these tables at
  all — don't assume it does when reasoning about isolation here.
- **A vault RPC error must never be read as "no per-tenant secret" (absent).** `resolve_secret`
  (`app/tenancy/secrets.py`) treats "the vault returned null" and "the vault timed out /
  5xx'd / 401'd" as opposite cases on purpose: only the first falls back to the shared env
  credential. Falling back on the second would silently book a different tenant into
  whichever real account the shared env key belongs to — the single most damaging bug this
  layer could ship. A stale cached secret is served instead, when one exists.
- **`get_tenant_secret`'s RPC derives `tenant_id` from the caller's own JWT claim, never a
  parameter.** A tenant-scoped JWT can ask for any `key_name` it likes and will only ever
  get *its own* tenant's secret back — verified live by having tenant B request tenant A's
  exact secret name and getting `null`. `set_tenant_secret` (the write side) is the mirror
  image: it takes `tenant_id` as a parameter because it's never called with a tenant-scoped
  JWT, only the Supabase secret key (onboarding), so there's no caller-supplied tenant_id to
  distrust.
- **`ToolNode` cannot be built once at graph-compile time, once MCP exists.** This was a real
  bug from Phase 1 through Phase 5 (`app/brain/graph.py` used to build
  `ToolNode(NATIVE_TOOLS)` a single time, from a static list), invisible only because nothing
  ever bound a tool outside that list. `reason` binds `native_tools_for(tenant, channel) +
  await load_mcp_tools(tenant)` **per tenant, per turn** — the moment a server-backed tool
  existed, the static `tools` node would reject any call to it
  (`"X is not a valid tool, try one of [...]"`), silently, with no useful log line. Fixed by
  `app/brain/nodes/tools.py`: a node that resolves the same per-tenant set `reason` just
  bound and builds a fresh `ToolNode` from it on every invocation. Reproduced and confirmed
  live during Phase 6 development by temporarily reverting to the old static node —
  `tests/test_mcp_tools_node.py` is the regression guard; don't revert this without moving
  the fix somewhere else first.
- **The MCP tool-list cache (`app/mcp/client.py`) is a correctness requirement, not a
  latency one.** `MultiServerMCPClient` is stateless — every `get_tools()` opens fresh
  sessions — so without a cache, `reason` (which binds tools) and the dynamic `tools` node
  (which executes them) would each independently reconnect. If a flaky server answered
  differently between the two calls in the same turn, the model could emit a call nothing
  can run. The cache is keyed per tenant with a fingerprint over the *resolved* connection
  set (post-secret-substitution), so a rotated Vault credential or an edited server list
  invalidates it immediately rather than waiting out the TTL.
- **MCP is HTTP-only by default; `stdio` is a deliberate off switch, not an oversight.** A
  `command` string in tenant config is arbitrary code execution on the one box holding every
  tenant's secrets and every tenant's data. `MCP_ALLOW_STDIO=false` refuses any
  `transport: "stdio"` server with a WARNING unless an operator opts in explicitly
  (`app/mcp/connections.py`).
- **Never log a raw MCP connection.** With query-parameter auth (Tavily's hosted server
  authenticates via `?tavilyApiKey=...`, not a header) the URL *is* the credential — a
  plain `logger.warning("...%r", connection)` would leak it exactly like an unredacted Vapi
  payload would leak Twilio credentials. `app/mcp/connections.py::redacted()` strips the
  entire query string and every header value, unconditionally; use it before any MCP
  connection dict reaches a log line.
- **`MCP_SOURCE=supabase` is the one tenant-config read path that flipped to Supabase
  early, on purpose — this does NOT mean `TENANT_SOURCE` is safe to flip too.**
  `app/mcp/registry.py::servers_for()` is only ever called from inside
  `load_mcp_tools`, which is already async, already gated on `MCP_ENABLED` (off by
  default), and already degrades to `[]` on any failure — none of which is true of the
  full tenant-config read path, whose flip stays deferred (`plans/phase10.md` item 8)
  because `tests/conftest.py`'s `isolated_runtime` walks `get_repository().list_ids()`
  in an autouse fixture that runs before that path could safely point at Supabase.
  Adding a server to a live `MCP_SOURCE=supabase` tenant is one row insert
  (`scripts/register_mcp_server.py`) — no redeploy, unlike every other tenant-config edit.
- **`LANGCHAIN_TRACING_V2`/`LANGCHAIN_API_KEY`/`LANGCHAIN_PROJECT` were in `.env.example`
  since Phase 1 and did nothing under uvicorn until Phase 7.** They were never real
  `Settings` fields (`extra="ignore"` swallowed them), and nothing in the repo calls
  `load_dotenv()` — so pydantic-settings read `.env` without exporting to `os.environ`,
  and LangChain's tracer reads `os.environ`, not `Settings`. It happened to work under
  `langgraph dev` (which loads `.env` itself via `langgraph.json`), which is exactly why
  this went unnoticed for six phases. Now real fields, exported into `os.environ` in
  `app/main.py`'s `lifespan` before `get_graph()` is built.
- **`infra/Dockerfile`'s `$PORT` handling needs `sh -c ... exec`, not a plain `CMD` array.**
  Railway injects `$PORT` at runtime, which a JSON-array `CMD` never expands (it's not a
  shell). `sh -c "exec uvicorn ... --port ${PORT:-8000}"` gets the expansion; the `exec` is
  load-bearing too — without it, `sh` stays PID 1 and forwards nothing, so a redeploy's
  SIGTERM never reaches uvicorn and `--timeout-graceful-shutdown` never gets a chance to
  drain an in-flight SSE stream.
- **One worker, one replica is a hard constraint on this codebase, not a conservative
  default.** `app/brain/metrics.py`'s `TurnCounter`, `app/channels/widget_auth.py`'s
  per-process fallback session secret, and `app/channels/ratelimit.py`'s rate limiter are
  all process-local state with zero cross-process coordination. A second worker or replica
  doesn't crash anything — it just makes the rate limiter quietly too permissive and lets
  widget sessions signed by one process fail verification on another. Silent and in the
  dangerous direction, which is worse than a crash.
- **Provision Vapi *before* deploying, never after.** `scripts/provision_vapi.py` writes
  `vapi.assistant_id` into the tenant's committed JSON, and `infra/Dockerfile` bakes
  `content/` into the image at build time. Deploy first and the running image's tenant
  JSON has no assistant id yet — `resolve_tenant_id`'s `find_by_assistant_id` misses
  silently, and the caller hears the greeting (spoken by TTS with no LLM round trip) and
  then silence on every subsequent turn, while `/health` stays green throughout.
- **The Cal.com MCP OAuth grant lives entirely in Vault, keyed per tenant — there is no
  shared fallback, unlike `CALCOM_API_KEY`.** `resolve_secret`'s "vault error is never
  absent" rule (above) still applies, but `app/mcp/oauth.py::_load_credentials` has no
  `env_value` to fall back to even on a genuine "no secret" result, because a shared
  refresh token would mean every `mcp_calcom` tenant authorizes into the *same* Cal.com
  account — the one design this layer exists to avoid. A tenant with no grant gets a
  `CalcomOAuthError` naming the exact `authorize_calcom` command to fix it, every time,
  not a silent cross-tenant leak.
- **`McpBookingProvider`'s MCP session cache is module-level, like `shared_async_client`'s
  client cache — not per-instance.** `get_booking_provider()` constructs a fresh
  `McpBookingProvider()` on every tool call (same as `CalcomBookingProvider`), so caching
  on `self` would cache nothing across calls. `app/tools/booking/mcp_calcom.py`'s
  `_session_cache` dict is module-global for exactly this reason — don't "clean up" it
  into an instance attribute.
- **`build_connection`'s `None`-means-skip-and-warn contract had to survive gaining an
  `auth: "oauth"` branch, because two callers need opposite behaviour from the same
  failure.** The long-tail tenant path (`app/mcp/client.py::_build_connections`) must
  degrade a bad server silently; the booking-critical path
  (`app/tools/booking/mcp_calcom.py::_connection_for`) must fail loudly as a
  `BookingError`. Rather than making `build_connection` raise for one caller and not the
  other, `_build_oauth_connection` keeps the existing never-raises contract, and
  `_connection_for` is the one that turns a `None` back into a `BookingError` — one
  implementation, two callers, each gets the failure mode it needs.
- **A tool argument shape this codebase could not verify offline, and had to be checked
  against a real account: `get_availability` / `create_booking` on Cal.com's hosted MCP
  server.** Cal.com's docs name the tools, not their parameters. Confirmed live
  2026-08-01 (plan §9 live check 3) — the guessed field names (matching what the proven
  REST provider already sends Cal.com's plain v2 API) turned out to be correct: a real
  availability query and a real booking both succeeded, and the booking matched an
  equivalent `"calcom"`-provider one when compared via Cal.com's own `/v2/bookings` API.
  `cancel_booking` / `reschedule_booking` are still unverified the same way — nothing
  calls them yet (`plans/phase10.md` item 5) — so don't assume they're equally safe.
  Don't read the offline tests alone as proof either way for any of the four; they prove
  the *provider's* logic (event-type resolution, error mapping, session caching), never
  Cal.com's actual schema — only a live call can do that, which is why this class of gap
  needed a real authorized grant to close, not just more unit tests.
- **`app/main.py`'s `lifespan` needed a second shutdown hook, not just
  `close_shared_clients()`.** Found live while latency-testing `McpBookingProvider`
  outside the request cycle: its per-tenant session cache
  (`app/tools/booking/mcp_calcom.py`) holds a live `streamablehttp_client` +
  `ClientSession` pair open indefinitely — that's the whole point of the cache — and
  nothing closed it on shutdown. Left alone, the interpreter tears the still-open async
  generators down at GC/exit time instead, from *outside* the task that opened them —
  observed live as "attempted to exit cancel scope in a different task" / "generator is
  already running" noise. Harmless in that nothing corrupted, but a real resource leak on
  every graceful shutdown, not cosmetic. Fixed by `aclose_calcom_mcp_sessions()`, called
  in `lifespan` right after `close_shared_clients()` — same pattern, second cache.
