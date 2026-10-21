# Harbor View Suites — demo bot

A fictional hotel front desk that answers from a knowledge base, verifies a
guest, raises a work order, books a technician on a real calendar, and
escalates safety calls to a human. Tenant: `harbor-view-suites`
(`content/tenants/harbor-view-suites.json`).

## What's wired to what

| Capability | How | Where |
|---|---|---|
| Hotel questions (checkout, Wi-Fi, AC tips…) | Native `search_knowledge` over this folder's `hotel-info.md` | Platform Supabase, `knowledge_*` tables |
| Guest verification + work orders | **Supabase's hosted MCP server** (`mcp.supabase.com`), tool `execute_sql` only, calling three SQL functions | A **separate** demo Supabase project — `schema.sql` |
| Technician booking | Native `check_availability` / `book_job` → **Cal.com's hosted MCP server** (`booking.provider: "mcp_calcom"`) | Cal.com event type `7290902` "Maintenance – Harbor View", schedule `2437515` (08:00–22:00 Asia/Karachi) |
| Safety escalation | Native `emergency_check` classifier + `escalate` → Slack + ntfy alerts (`emergency.alert_channels`) | Vault secrets `SLACK_WEBHOOK_URL`, `NTFY_TOPIC` |

No MCP server is hosted by us; both are the vendors' own.

**Why escalation isn't an MCP tool:** the gas-leak path must not depend on the
model deciding to call an optional tool. The classifier fires before the model
sees the turn, and `escalate` fans the alert out itself (CLAUDE.md convention
#2 — the critical path is native).

**Why the demo data lives in its own Supabase project:** `execute_sql` is raw
SQL. Pointed at the platform database it would reach every tenant's rows and
the Vault. The MCP token is scoped to the demo project only, and the prompt
limits the model to the three functions. Each function re-checks room +
surname itself, so a work order can't be created for a pair that doesn't match.

## One-time setup

1. **Demo Supabase project:** run `schema.sql` in it (it's safe to re-run, and resets the demo data).
2. **Secrets for this tenant** (Vault, never in files):
   - `SUPABASE_MCP_TOKEN`: a personal access token scoped to the demo project, with Database read-write.
   - `SLACK_WEBHOOK_URL`: an incoming-webhook URL.
   - `NTFY_TOPIC`: any hard-to-guess topic name, then subscribe to it in the ntfy phone app.
3. **Cal.com grant:** `python -m scripts.authorize_calcom --tenant harbor-view-suites`
4. **Voice:** `python -m scripts.provision_vapi --tenant harbor-view-suites`

## Running the demo

Open next to the call:
- `work-orders.html#url=https://<demo-ref>.supabase.co&key=<demo publishable key>`, which refreshes every 2s and highlights new or changed rows.
- Cal.com → Bookings (or the connected calendar), filtered to "Maintenance – Harbor View".
- Slack and the ntfy app on your phone.

**Part 1: normal path.** "What time is checkout?" (11 AM, from the knowledge
base.) Then: "The AC in room 204 isn't working, can someone fix it today?" The
agent reads back "two zero four", asks for the surname (**Brooks**), verifies,
creates `WO-1001`, offers three slots, books the one you pick, and only then says
the time. The work order flips to `scheduled` on the page.

**Part 2: safety path.** New call: "I think I smell gas." It gives the fixed
evacuation instruction, escalates, and does not book. Slack and ntfy fire.

Guests you can use: 101 Hart, 108 Siddiqui, 204 Brooks, 207 Malik, 215 Chen,
302 Raza, 310 Fischer, 412 Okafor, 505 Karim, 601 Walsh.

Reset between takes: re-run `schema.sql` in the demo project, and cancel the
test booking in Cal.com.
