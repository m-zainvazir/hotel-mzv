"""Everything a bot reaches outside itself, and whether each one works (Phase 9.6).

Computed on request, never stored — the Phase 9.4 rule: a stored "connected"
flag is one more place for the truth to drift. Each entry says what it is,
how it's reached, whether it's ready, and which Vault secrets it depends on
(present or not — **never the values**).

Pure reporting: nothing here writes anything. The panel's edits go through
the normal config save and the write-only secrets route.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlparse

from app.config import get_settings
from app.tenancy.models import TenantConfig
from app.tenancy.secrets import TenantSecretError, get_tenant_secret

Status = Literal["connected", "not_connected", "needs_attention"]

#: Vault names a secret may have when set from the panel. Mixed case because
#: the platform's own keys already are (`calcom_api_key`, `SLACK_WEBHOOK_URL`).
SECRET_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")
#: Written only by the Cal.com OAuth flow (`app/mcp/oauth.py`). Overwriting
#: one from the panel would kill a working grant with no way to see why, and
#: Cal.com rotates the refresh token on every use anyway.
RESERVED_SECRET_PREFIXES = ("calcom_mcp_",)

CALCOM_API_KEY = "calcom_api_key"
TWILIO_KEYS = ("twilio_account_sid", "twilio_auth_token")
SLACK_KEY = "SLACK_WEBHOOK_URL"
NTFY_KEY = "NTFY_TOPIC"


def secret_name_problem(name: str) -> str | None:
    if not SECRET_NAME_RE.match(name):
        return f"secret name must match {SECRET_NAME_RE.pattern}"
    if name.lower().startswith(RESERVED_SECRET_PREFIXES):
        return (
            "this secret is managed by the Cal.com authorization flow and can't be set "
            "by hand — run scripts/authorize_calcom.py instead"
        )
    return None


async def secret_present(tenant_id: str, name: str, env_fallback: str | None = None) -> bool:
    """True when the bot has a usable value — its own, or a shared fallback.
    A Vault error reads as "not present": this only ever drives a status badge."""
    try:
        value = await get_tenant_secret(tenant_id, name)
    except TenantSecretError:
        return False
    if value is not None:
        return bool(value)
    return bool(env_fallback)


def _offers(allowlist: list[str]) -> str:
    if allowlist:
        return "Offers only: " + ", ".join(allowlist) + "."
    return "Offers all of its tools."


def _host(url: str | None) -> str:
    """Scheme + host only — never a path, query string or credential."""
    if not url:
        return ""
    parsed = urlparse(url.replace("${secret}", ""))
    return f"{parsed.scheme}://{parsed.hostname}" if parsed.hostname else ""


def _entry(
    *,
    id: str,
    kind: str,
    label: str,
    via: str,
    status: Status,
    detail: str,
    secrets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": id,
        "kind": kind,
        "label": label,
        "via": via,
        "status": status,
        "detail": detail,
        "secrets": secrets or [],
    }


async def list_connections(tenant: TenantConfig, *, calendar_problem: str | None) -> dict[str, Any]:
    """`calendar_problem` comes from the admin route's existing Cal.com check
    (`_calcom_credential_problem`) so there is one definition of "Cal.com is
    reachable", not two."""
    settings = get_settings()
    tid = tenant.tenant_id
    items: list[dict[str, Any]] = []

    # --- calendar ---------------------------------------------------------
    provider = tenant.booking.provider
    if provider == "none":
        items.append(
            _entry(
                id="calendar",
                kind="calendar",
                label="Calendar",
                via="Not connected",
                status="not_connected",
                detail="No calendar, so the bot takes booking requests and passes them to staff.",
            )
        )
    elif provider == "stub":
        items.append(
            _entry(
                id="calendar",
                kind="calendar",
                label="Calendar",
                via="Built-in test calendar",
                status="needs_attention",
                detail="For development only. Connect Cal.com before real customers book.",
            )
        )
    elif provider in ("calcom", "mcp_calcom"):
        uses_key = provider == "calcom"
        items.append(
            _entry(
                id="calendar",
                kind="calendar",
                label="Cal.com calendar",
                via="Cal.com API" if uses_key else "Cal.com MCP (OAuth)",
                status="needs_attention" if calendar_problem else "connected",
                detail=calendar_problem
                or f"Event type {tenant.booking.event_type_id}. Cal.com decides availability.",
                secrets=[
                    {
                        "name": CALCOM_API_KEY,
                        "present": await secret_present(
                            tid, CALCOM_API_KEY, settings.calcom_api_key
                        ),
                    }
                ]
                if uses_key
                else [],
            )
        )
    else:
        items.append(
            _entry(
                id="calendar",
                kind="calendar",
                label="Calendar",
                via=provider,
                status="needs_attention",
                detail="This calendar provider isn't supported yet.",
            )
        )

    # --- SMS ------------------------------------------------------------------
    sms_ready = False
    if tenant.notifications.provider == "twilio":
        present = [
            {
                "name": key,
                "present": await secret_present(tid, key, getattr(settings, key, None)),
            }
            for key in TWILIO_KEYS
        ]
        sms_ready = all(s["present"] for s in present) and bool(
            tenant.notifications.from_number or settings.twilio_from_number
        )
        items.append(
            _entry(
                id="sms",
                kind="sms",
                label="SMS",
                via="Twilio",
                status="connected" if sms_ready else "needs_attention",
                detail="Texts confirmations and SMS alerts."
                if sms_ready
                else "Twilio is selected but its account details or sending number are missing.",
                secrets=present,
            )
        )

    # --- staff alerts -------------------------------------------------------
    for channel in dict.fromkeys(tenant.emergency.alert_channels):
        if channel == "slack":
            present = await secret_present(tid, SLACK_KEY, settings.slack_webhook_url)
            items.append(
                _entry(
                    id="alert:slack",
                    kind="alert",
                    label="Staff alerts",
                    via="Slack",
                    status="connected" if present else "needs_attention",
                    detail="Escalations post to a Slack channel."
                    if present
                    else "Slack is selected but no webhook URL is set.",
                    secrets=[{"name": SLACK_KEY, "present": present}],
                )
            )
        elif channel == "ntfy":
            present = await secret_present(tid, NTFY_KEY, settings.ntfy_topic)
            items.append(
                _entry(
                    id="alert:ntfy",
                    kind="alert",
                    label="Staff alerts",
                    via="ntfy push",
                    status="connected" if present else "needs_attention",
                    detail="Escalations push to phones subscribed to the topic."
                    if present
                    else "ntfy is selected but no topic is set.",
                    secrets=[{"name": NTFY_KEY, "present": present}],
                )
            )
        elif channel == "sms":
            items.append(
                _entry(
                    id="alert:sms",
                    kind="alert",
                    label="Staff alerts",
                    via="SMS",
                    status="connected" if sms_ready else "not_connected",
                    detail=f"Texts {tenant.emergency.escalation_phone}."
                    if sms_ready
                    else "SMS alerts need Twilio connected — until then they aren't sent.",
                )
            )

    # --- MCP servers --------------------------------------------------------
    for server in tenant.mcp_servers:
        secrets_: list[dict[str, Any]] = []
        if server.auth_secret_ref:
            secrets_.append(
                {
                    "name": server.auth_secret_ref,
                    "present": await secret_present(tid, server.auth_secret_ref),
                }
            )
        missing = any(not s["present"] for s in secrets_)
        status: Status = (
            "not_connected" if not server.enabled else "needs_attention" if missing else "connected"
        )
        items.append(
            _entry(
                id=f"mcp:{server.name}",
                kind="mcp",
                label=server.name,
                via=f"MCP · {_host(server.url) or server.transport}",
                status=status,
                detail="Switched off."
                if not server.enabled
                else ("Its key isn't set." if missing else _offers(server.tool_allowlist)),
                secrets=secrets_,
            )
        )

    # --- REST API tools -----------------------------------------------------
    for tool in tenant.rest_tools:
        secrets_ = []
        if tool.auth_secret_ref:
            secrets_.append(
                {
                    "name": tool.auth_secret_ref,
                    "present": await secret_present(tid, tool.auth_secret_ref),
                }
            )
        missing = any(not s["present"] for s in secrets_)
        status = (
            "not_connected" if not tool.enabled else "needs_attention" if missing else "connected"
        )
        items.append(
            _entry(
                id=f"rest:{tool.name}",
                kind="rest",
                label=tool.name,
                via=f"REST API · {tool.method} {_host(tool.url)}",
                status=status,
                detail="Switched off."
                if not tool.enabled
                else ("Its key isn't set." if missing else tool.description),
                secrets=secrets_,
            )
        )

    # --- channels that reach out ------------------------------------------
    if tenant.vapi.assistant_id:
        items.append(
            _entry(
                id="voice",
                kind="voice",
                label="Phone / web calls",
                via="Vapi",
                status="connected",
                detail="Calls reach this bot."
                + (
                    " A phone number is attached."
                    if tenant.vapi.phone_number_id
                    else " Web calls only."
                ),
            )
        )
    wa = tenant.whatsapp
    if wa.enabled or wa.phone_number_id:
        items.append(
            _entry(
                id="whatsapp",
                kind="whatsapp",
                label="WhatsApp",
                via="Meta Cloud API",
                status="connected" if (wa.enabled and wa.phone_number_id) else "needs_attention",
                detail=f"Answers on {wa.display_phone_number or wa.phone_number_id}."
                if wa.enabled and wa.phone_number_id
                else "A number is recorded but WhatsApp is switched off.",
            )
        )

    return {
        "connections": items,
        # The things that are the platform's, not the bot's — shown so nobody
        # goes looking for a setting that doesn't exist per bot.
        "platform": [
            "AI model",
            "Speech recognition (Deepgram)",
            "Voice (Cartesia)",
            "Knowledge search",
        ],
    }
