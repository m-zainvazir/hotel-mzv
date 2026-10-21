"""Escalation alert fan-out: SMS, Slack, ntfy.

`escalate` used to send exactly one alert — an SMS to `escalation_phone` via
the tenant's notifier. A tenant can now list several `emergency.alert_channels`
and every one fires in parallel, each isolated from the others: a Slack outage
must never stop the ntfy push, and neither may stop the escalation itself
(`escalate` records the escalation *before* calling this).

This is deliberately native, not an MCP tool the model may or may not call.
The emergency path is tier 1 (CLAUDE.md convention #2) — "the model forgot to
notify anyone" is not an acceptable failure mode on a gas leak.

Destinations are secrets, resolved per tenant from Vault with a shared env
fallback (the same `resolve_secret` rule as `CALCOM_API_KEY`):

- Slack: `SLACK_WEBHOOK_URL` — an incoming-webhook URL *is* the credential.
- ntfy: `NTFY_TOPIC` — anyone who knows a topic name can read it, so it is
  treated like one too.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from app.config import get_settings
from app.tenancy.models import TenantConfig
from app.tenancy.secrets import resolve_secret
from app.tools.messaging.base import MessagingError
from app.tools.providers import get_notifier

logger = logging.getLogger(__name__)

SLACK_SECRET = "SLACK_WEBHOOK_URL"
NTFY_SECRET = "NTFY_TOPIC"

#: Test hook — injected in place of a real client for every alert channel.
_client_override: httpx.AsyncClient | None = None


def set_alert_client(client: httpx.AsyncClient | None) -> None:
    global _client_override
    _client_override = client


async def send_escalation_alerts(tenant: TenantConfig, *, body: str) -> dict[str, bool]:
    """Fire every configured alert channel; return {channel: delivered}.

    Never raises — a failed channel is logged and reported as False.
    """
    channels = list(dict.fromkeys(tenant.emergency.alert_channels))
    senders = {"sms": _send_sms, "slack": _send_slack, "ntfy": _send_ntfy}
    results = await asyncio.gather(
        *(senders[name](tenant, body) for name in channels), return_exceptions=True
    )
    delivered: dict[str, bool] = {}
    for name, result in zip(channels, results, strict=True):
        if isinstance(result, BaseException):
            # type() as well as str(): str() of an httpx timeout is empty.
            logger.error(
                "escalation alert failed tenant=%s channel=%s error=%s: %s",
                tenant.tenant_id,
                name,
                type(result).__name__,
                result,
            )
            delivered[name] = False
        else:
            delivered[name] = True
    return delivered


async def _send_sms(tenant: TenantConfig, body: str) -> None:
    await get_notifier(tenant).send_sms(
        tenant, to=tenant.emergency.escalation_phone, body=body, kind="alert"
    )


async def _send_slack(tenant: TenantConfig, body: str) -> None:
    settings = get_settings()
    url = await resolve_secret(tenant.tenant_id, SLACK_SECRET, settings.slack_webhook_url)
    if not url:
        raise MessagingError(f"no {SLACK_SECRET} configured for {tenant.tenant_id}")
    payload = {"text": f":rotating_light: *{tenant.name}*\n{body}"}
    async with _client() as client:
        response = await client.post(url, json=payload)
    if response.status_code >= 400:
        # Never log `url` — the webhook URL is the credential.
        raise MessagingError(f"Slack webhook returned {response.status_code}")


async def _send_ntfy(tenant: TenantConfig, body: str) -> None:
    settings = get_settings()
    topic = await resolve_secret(tenant.tenant_id, NTFY_SECRET, settings.ntfy_topic)
    if not topic:
        raise MessagingError(f"no {NTFY_SECRET} configured for {tenant.tenant_id}")
    headers = {
        # Header values must be latin-1; a business name may not be.
        "Title": f"Escalation - {tenant.name}".encode("ascii", "ignore").decode(),
        "Priority": "urgent",
        "Tags": "rotating_light",
    }
    async with _client() as client:
        response = await client.post(
            f"{settings.ntfy_base_url.rstrip('/')}/{topic}",
            content=body.encode("utf-8"),
            headers=headers,
        )
    if response.status_code >= 400:
        raise MessagingError(f"ntfy returned {response.status_code}")


class _client:
    """An injected test client is used as-is and never closed; otherwise a
    short-lived one. Alerts are rare, so pooling buys nothing here."""

    async def __aenter__(self) -> httpx.AsyncClient:
        if _client_override is not None:
            self._owned = None
            return _client_override
        self._owned = httpx.AsyncClient(timeout=get_settings().alert_timeout_seconds)
        return self._owned

    async def __aexit__(self, *exc: object) -> None:
        if self._owned is not None:
            await self._owned.aclose()
