# Phase 9.6 — Plain config, a Connections panel, and REST API tools

**Goal:** an operator (and later, a customer building their own bot) can set up a
bot completely from `/admin` — no Claude Code, no scripts — and the Config tab is
short enough to read in one screen. Everything a bot reaches outside itself is
listed in one place, with its state, and can be added from that same place.

Decisions (2026-10-04, from the operator):

| # | Decision | Consequence |
|---|---|---|
| D1 | No calendar connected → no booking. The bot takes name, number and the request, then alerts staff. | New `booking.provider: "none"` (the default for new bots). Booking tools are not bound for it. |
| D2 | The greeting moves to the AI Prompt tab as an "Opening line". | Still spoken instantly (Vapi `firstMessage`, widget bubble, voice page) — zero added latency. |
| D3 | "Add connection" offers MCP servers, built-in services, **and a generic REST API tool**. | New tier-2 tool source beside MCP (`rest_tools`), with SSRF guards and Vault-held credentials. |
| D4 | Persona, hours and greeting leave the Config tab for **all** bots and templates. | Hours stop existing as a concept outside the internal test calendar. |
| D5 | The four display-only MCP entries on Harbor View are removed. | Connections shows only what's real. |

## What "connected" means

Computed, never stored (the Phase 9.4 rule: a stored `connected` flag is one more
thing to drift). `GET /admin/api/tenants/{id}/connections` returns one entry per
external dependency:

| Kind | Source of truth | "Connected" when |
|---|---|---|
| Calendar | `booking.provider` + event type + credential | Cal.com REST: API key resolvable · Cal.com MCP: OAuth grant present (`has_grant`) · `none`: never |
| SMS | `notifications.provider` | Twilio with credentials resolvable |
| Staff alerts | `emergency.alert_channels` | per channel: Slack/ntfy secret present, SMS = SMS connected |
| MCP server | `mcp_servers[]` | enabled + its secret (if referenced) present |
| REST API tool | `rest_tools[]` | enabled + its secret (if referenced) present |
| Voice (phone) | `vapi.assistant_id` | assistant provisioned |
| WhatsApp | whatever Phase 9.5-WhatsApp stores | (re-read that session's model once it lands) |

Shared platform services (Gemini, Deepgram, Cartesia, the knowledge store) are
shown as a single "Platform" line, not per-bot connections — the bot owner can't
change them.

## Secrets from the panel

Today every credential goes in through a script (`onboard_tenant`,
`register_mcp_server`, ad-hoc `set_tenant_secret`). New routes, operator-only like
every other credential surface:

- `PUT /admin/api/tenants/{id}/secrets/{key}` → `set_tenant_secret` (Vault).
  **Write-only**: no route ever returns a value. Key names validated
  (`^[A-Z][A-Z0-9_]{1,63}$`).
- `GET /admin/api/tenants/{id}/secrets` → names known to config + present/absent,
  never values.
- `DELETE` → overwrite with empty; `resolve_secret` already treats empty as absent?
  (verify — if not, make it).

The UI renders a secret as `••••• set ✓  [Replace]`, never a value.

## REST API tools (D3)

A tenant-configured HTTP endpoint the model can call, beside MCP in tier 2.
Rides in the `config` JSONB (outside `_TENANT_COLUMNS`) like `links`/`flows`, so
**no migration**.

```jsonc
"rest_tools": [{
  "name": "order_status",                 // tool name the model sees: api_order_status
  "description": "Look up an order by its number.",   // what the model reads
  "enabled": true,
  "method": "GET",                        // GET | POST | PUT | PATCH | DELETE
  "url": "https://api.example.com/orders/{order_id}",
  "headers": {"Authorization": "Bearer ${secret}"},
  "auth_secret_ref": "SHOP_API_KEY",      // Vault; same ${secret} substitution as MCP
  "params": [
    {"name": "order_id", "type": "string", "in": "path",  "required": true,
     "description": "The order number the caller reads out"}
  ],
  "timeout_seconds": 8
}]
```

Safety, decided up front rather than discovered:

1. **SSRF**: `https` only; the host is resolved and refused if private, loopback,
   link-local, reserved or multicast — reusing `app/rag/crawl.py`'s check — and
   redirects are not followed. Tenant-typed URLs are attacker input.
2. **Secrets**: only by `${secret}` reference, substituted at call time; the URL and
   headers are redacted before any log line (same rule as MCP connections).
3. **Arguments**: typed by `params` (a generated Pydantic model), so the model can't
   add fields; path params are URL-encoded; body params go as JSON.
4. **Results**: status code + body, truncated (e.g. 4 KB), wrapped as *untrusted
   data* the same way Supabase's MCP server does, so an API response can't issue
   instructions.
5. **Writes**: `POST/PUT/PATCH/DELETE` tools say so in their description; a
   per-turn cap (e.g. 3 calls per tool) stops a looping model from hammering an API.
6. **Bind/execute consistency**: `reason` and the `tools` node already share
   `native_tools_for + load_mcp_tools`. Both switch to one
   `external_tools_for(tenant)` (MCP + REST), so the lists can't diverge — the
   Phase 6 lesson.

Display: tool rows show `REST API` as the route; `is_slow_tool` already treats any
non-native tool as slow, so it gets an acknowledgement.

## The new Config tab

Top to bottom, nothing else visible by default:

1. **Basics** — Name, Timezone, Status.
2. **Connections** — the cards above, each with state and an edit form, plus
   **+ Add connection**: Calendar (Cal.com API key + event type), Slack alerts,
   ntfy alerts, SMS (Twilio), MCP server, REST API tool.
3. **Safety & handoff** — danger keywords, the fixed safety message, handoff
   phrases, escalation phone.
4. **Channels** — chat / voice / WhatsApp on-off, public voice link, widget colour
   and allowed sites, show tool calls.
5. **Advanced** (collapsed) — services, buttons, flows, interface switches,
   knowledge tuning, voice tuning, ids (phone numbers, widget keys, Vapi wiring).

Gone from the tab: greeting (→ AI Prompt tab), persona (→ the prompt itself),
hours (D1/D4), the Booking and Notifications sections (→ Connections), the MCP
servers section (→ Connections).

## Data changes

- `booking.provider` gains `"none"`; **new bots and all templates default to it.**
  `stub` stays for tests and local dev only, and is not offered in the panel.
- `native_tools_for`: no `check_availability`/`book_job`/`cancel_booking`/
  `reschedule_booking`/`send_confirmation` when the provider is `none`.
  `NATIVE_TOOLS` stays frozen at five (the test that guards it keeps its meaning);
  this is binding, not membership.
- Prompt: with no calendar, `${services}`'s section tells the model to take name,
  number and what they need, then `escalate` with reason `"Booking request: …"`.
- `greeting` becomes optional; empty → `"Hi, thanks for contacting {name}. How can I
  help?"` so no channel ever has nothing to say.
- `persona` stays in the model (no data loss) but is no longer edited anywhere. The
  shared template renders the `Persona:` line only when it's non-empty.
- `hours` stays in the model for `stub` only; the panel never shows it.

## Migrating the live bots

One script, `scripts/migrate_phase_9_6.py`, **dry-run by default**, writing through
`save_tenant` so every change is a version in the Versions tab and revertible:

| Bot | Change |
|---|---|
| on `stub` (northside-plumbing, playmouth1/2, test-clinic) | → `provider: "none"`, `hours: {}` |
| on Cal.com (hotel-mzv, harbor-view-suites) | `hours: {}` (already ignored) |
| with a persona and a prompt override containing `${persona}` | persona text substituted into the override, field cleared |
| harbor-view-suites | the four disabled display MCP entries removed |

Prints a per-bot diff before writing anything.

## Steps

1. **Model + binding** — `provider: "none"`, optional greeting, `native_tools_for`
   gating, prompt for the no-calendar case, templates updated. Tests: a `none` bot
   binds no booking tools and its prompt says to take details and escalate.
2. **REST tools backend** — model, loader, SSRF guard, redaction, truncation,
   per-turn cap, `external_tools_for`. Tests: path/query/body encoding, private IP
   refused, redirect not followed, secret never in a log line, oversize response
   truncated, a `none`-tenant graph turn that calls a REST tool end to end.
3. **Secrets + connections routes** — write-only secret PUT/DELETE, presence GET,
   computed connections GET. Tests: no route ever returns a secret value; tenant A
   can't set tenant B's secret; key-name validation.
4. **Admin UI** — new Config layout, Connections cards + Add flows, Opening line on
   the AI Prompt tab, New Bot form trimmed (name, timezone, template, optional Cal.com).
   `tsc` is the wire-contract guard — every new route gets an accurate type.
5. **Migration** — dry run, review, run; Harbor View's display MCPs removed.
6. **Live check** — a real REST tool against a public test API (e.g. a JSON echo
   service), a calendar-less bot taking a booking request to a Slack alert, and the
   whole Config tab clicked through in a browser.

## Acceptance

- A brand-new bot can be created, given a Cal.com key, a Slack alert and a REST
  tool, and answer a call using all three — **without leaving `/admin`**.
- The Config tab shows Basics, Connections, Safety, Channels and a collapsed Advanced
  — nothing else.
- No admin route returns a secret value. A REST tool cannot reach a private address.

## Not in this phase

- Cal.com **OAuth** from the browser (the MCP route): needs a hosted callback route;
  the API-key route covers "connect a calendar" today. `authorize_calcom` stays.
- Importing REST tools from an OpenAPI spec — a natural next step once hand-made
  ones are proven.
- Per-customer logins (`plans/phase10.md` item 14) — this phase makes the panel
  self-serve; who may log in to it is still operator-only.

## Implementation record

### Steps 1–5 — done, offline-tested (2026-10-04; 1535 tests, ruff clean, both bundles build)

- **No calendar is a real state.** `booking.provider: "none"`; `native_tools_for` binds no
  booking tool (`check_availability`, `book_job`, `send_confirmation`, `cancel_booking`,
  `reschedule_booking`); `${services}` carries the take-details-and-escalate rule; the
  shared template's booking how-to moved into `${booking_rules}` so a calendar-less bot
  never reads instructions for tools it doesn't have. `"stub"` stays the *model* default so
  old configs and the test suite keep their meaning; templates, new bots and clones start
  on `"none"` (a clone never inherits a calendar — its source's OAuth grant is keyed to the
  source's id anyway).
- **`greeting` is optional**, read everywhere through `TenantConfig.opening_line` (never
  empty). Edited on the AI Prompt tab as "Opening line".
- **REST API tools** (`app/external/rest.py`, `TenantConfig.rest_tools`): SSRF guard with a
  non-blocking resolve, no redirects, Vault `${secret}`, encoded path values, untrusted-data
  wrapper, 4 KB cap, 5 calls/tool/conversation/minute. `app/external/__init__.py::
  external_tools_for` is now the one source of non-native tools for both `reason` and the
  `tools` node. Live-checked: a real GitHub API call (200, 838 ms, truncated), and both
  `169.254.169.254` and `localtest.me` (real DNS → 127.0.0.1) refused before any request.
- **Connections + write-only secrets routes** (`app/tenancy/connections.py`): computed,
  never stored; presence only, never values — guarded structurally (the only `/secrets`
  routes are PUT and DELETE). `calcom_mcp_*` keys refused: only the OAuth flow writes them.
  `rest_tools` joined `OPERATOR_ONLY_PATHS`.
- **Admin**: Config is Basics → Connections → Safety & handoff → Channels → Chat widget →
  collapsed Advanced. Hours, Booking, Notifications and MCP sections and the health tiles
  are gone. New Bot asks for id, name, escalation phone and timezone only. Form fields moved
  to `admin/src/views/fields.tsx`.

### Still owed

- **Run the migration after this code is deployed — not before.** Production reads the same
  Supabase project, and the code running there doesn't know `provider: "none"`; writing it
  first would make those bots fail to load. Dry run (2026-10-04): harbor-view-suites,
  hotel-mzv, playmouth1/2, test-clinic would change; northside-plumbing is skipped (has an
  unpublished draft).
- **A real browser click-through** of the new Config tab and every Add-connection form.
