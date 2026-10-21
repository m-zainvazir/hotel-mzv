"""Phase 9.6 migration: plain config for every live bot.

    python -m scripts.migrate_phase_9_6            # dry run — prints, writes nothing
    python -m scripts.migrate_phase_9_6 --apply    # migrate (each change is a version)

Per bot, from its LIVE config in Supabase:

* `hours` → `{}` — hours are gone from the product (plans/phase9.6.md D4).
* `booking.provider: "stub"` → `"none"` — no calendar connected, so the bot
  takes booking requests for staff instead of offering simulated slots (D1).
* `persona`: when the bot's own prompt uses `${persona}`, the text is written
  into the prompt and the field cleared, so nothing is lost and nothing is left
  that can't be edited. A bot on the shared template keeps its persona (the
  template still renders it) and is reported, so someone can move it into a
  prompt by hand.
* `harbor-view-suites`: the four disabled display-only MCP entries are removed
  (D5) — Connections shows only what's real.

Writes go through the normal draft → deploy path, so every change is a row
in the bot's Versions tab and one click reverts it. A bot that already has an
unpublished draft is **skipped and reported**: migrating it would either
overwrite someone's half-finished edit or publish it unreviewed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.config import get_settings
from app.logging_config import force_utf8_console
from app.tenancy import admin as tenancy_admin
from app.tenancy.loader import get_repository, set_repository
from app.tenancy.models import TenantConfig
from app.tenancy.supabase_repository import SupabaseTenantRepository

_DISPLAY_ONLY_MCP = {"shopify", "ntfy", "slack", "cal"}


def migrate(config: TenantConfig) -> tuple[TenantConfig, list[str], list[str]]:
    """(new config, changes made, things a person should look at)."""
    data = config.model_dump(mode="json")
    changes: list[str] = []
    notes: list[str] = []

    if data.get("hours"):
        data["hours"] = {}
        changes.append("hours removed")

    if data["booking"]["provider"] == "stub":
        data["booking"]["provider"] = "none"
        changes.append("calendar: built-in test calendar → none (booking requests go to staff)")

    persona = (data.get("persona") or "").strip()
    override = data.get("system_prompt_override") or ""
    if persona:
        if override and "${persona}" in override:
            data["system_prompt_override"] = override.replace("${persona}", persona)
            data["persona"] = ""
            changes.append("persona written into the bot's own prompt")
        elif override:
            data["persona"] = ""
            changes.append("persona cleared (its prompt never used it)")
        else:
            notes.append(
                "uses the shared template, which still shows its persona — move it into a "
                "custom prompt on the AI Prompt tab if you want to edit it"
            )

    if config.tenant_id == "harbor-view-suites":
        kept = [
            s
            for s in data.get("mcp_servers", [])
            if not (s["name"] in _DISPLAY_ONLY_MCP and not s["enabled"])
        ]
        if len(kept) != len(data.get("mcp_servers", [])):
            data["mcp_servers"] = kept
            changes.append("display-only MCP entries removed")

    return TenantConfig.model_validate(data), changes, notes


async def main(apply: bool) -> int:
    settings = get_settings()
    if settings.tenant_source != "supabase":
        print("TENANT_SOURCE is not 'supabase' — this migrates the live bots, so run it there.")
        return 2
    repo = SupabaseTenantRepository(fallback=get_repository())
    await repo.refresh()
    set_repository(repo)

    failures = 0
    for tenant_id in sorted(repo.list_ids()):
        config = repo.get(tenant_id)
        if config.status == "archived":
            continue
        new, changes, notes = migrate(config)
        label = f"{tenant_id} ({config.name})"
        if not changes:
            print(f"· {label}: nothing to change" + (f" — note: {notes[0]}" if notes else ""))
            continue

        draft, _ = await tenancy_admin.get_draft(tenant_id)
        if draft is not None:
            print(
                f"! {label}: SKIPPED — has an unpublished draft. Deploy or discard it, then re-run."
            )
            continue

        print(f"→ {label}:")
        for change in changes:
            print(f"    - {change}")
        for note in notes:
            print(f"    note: {note}")
        if not apply:
            continue
        try:
            await tenancy_admin.save_draft(new, expected_version=None)
            version = await tenancy_admin.deploy_tenant(
                tenant_id, note="Phase 9.6: plain config", deployed_by="migrate_phase_9_6"
            )
            print(f"    ✓ deployed as version {version.version_number}")
        except Exception as exc:  # noqa: BLE001 — report and carry on with the next bot
            failures += 1
            print(f"    ✗ failed: {type(exc).__name__}: {exc}")

    if not apply:
        print("\nDry run — nothing written. Re-run with --apply to migrate.")
    return 1 if failures else 0


if __name__ == "__main__":
    force_utf8_console()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    sys.exit(asyncio.run(main(args.apply)))
