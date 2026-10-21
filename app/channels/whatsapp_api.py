"""The Graph API client for WhatsApp sends (Phase 9.5, Step 2).

Every call is made AS a bot: `token_for(tenant)` picks the credential (the
Option A / Option B rule, app/channels/whatsapp_tokens.py) and the bot's own
`phone_number_id` picks the number. The bearer goes on each request, never
on the shared client, so one pooled client serves every bot and no client
object ever holds a credential.

Failures surface as `WhatsAppSendError` carrying Meta's error code and a
category (`app/channels/whatsapp_schema.py::classify_error`), so the turn
runner (Step 4) can tell "try again" from "the 24h window closed" from "the
token died" without parsing strings. Logged with `type(exc).__name__` beside
the message — `str()` of an httpx timeout is empty (CLAUDE.md).
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.channels.whatsapp_schema import (
    ErrorCategory,
    MetaError,
    classify_error,
    graph_url,
    parse_graph_error,
    read_receipt,
)
from app.channels.whatsapp_tokens import WhatsAppNotConnectedError, token_for
from app.config import get_settings
from app.tenancy.models import TenantConfig
from app.tools.http_client import shared_async_client

logger = logging.getLogger(__name__)

#: Fields the admin status card (Step 8) reads off a number.
NUMBER_INFO_FIELDS = (
    "display_phone_number,verified_name,name_status,quality_rating,"
    "platform_type,status,messaging_limit_tier,code_verification_status"
)

#: Hosts Meta serves inbound media from. Our bearer token is only ever sent
#: to these: a media URL comes from a signed webhook, but sending a
#: credential to whatever host a payload names is how tokens leak.
_MEDIA_HOST_SUFFIXES = (".fbsbx.com", ".facebook.com", ".fbcdn.net", ".whatsapp.net")


class WhatsAppSendError(RuntimeError):
    """A Graph API call failed. `category` says what kind of failure."""

    def __init__(
        self,
        message: str,
        *,
        category: ErrorCategory = "unknown",
        status: int | None = None,
        error: MetaError | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.status = status
        self.error = error

    @property
    def retryable(self) -> bool:
        return self.category == "retry"

    @property
    def code(self) -> int | None:
        return self.error.code if self.error else None


def _client() -> httpx.AsyncClient:
    settings = get_settings()
    # No base_url and no credentials on it: every URL is absolute
    # (`graph_url`) and every request carries its own bot's bearer.
    return shared_async_client(
        "whatsapp-graph", base_url="", timeout=settings.whatsapp_timeout_seconds
    )


async def _request(
    tenant: TenantConfig,
    method: str,
    url: str,
    *,
    json: dict | None = None,
    params: dict | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    token = await token_for(tenant)
    active = client or _client()
    where = f"{method} {urlsplit(url).path}"
    try:
        response = await active.request(
            method, url, json=json, params=params, headers={"Authorization": f"Bearer {token}"}
        )
    except httpx.TimeoutException as exc:
        raise WhatsAppSendError(
            f"WhatsApp {where} timed out ({type(exc).__name__}) for bot {tenant.tenant_id!r}",
            category="retry",
        ) from exc
    except httpx.HTTPError as exc:
        raise WhatsAppSendError(
            f"WhatsApp {where} failed ({type(exc).__name__}: {exc}) for bot {tenant.tenant_id!r}",
            category="retry",
        ) from exc

    body = _json_or_none(response)
    if response.status_code >= 400:
        error = parse_graph_error(body)
        if error is not None:
            category = classify_error(error.code)
        else:
            category = "retry" if response.status_code >= 500 else "unknown"
        raise WhatsAppSendError(
            f"WhatsApp {where} -> {response.status_code} for bot {tenant.tenant_id!r}: "
            f"code={error.code if error else None} {error.message if error else ''}".rstrip(),
            category=category,
            status=response.status_code,
            error=error,
        )
    return body if isinstance(body, dict) else {}


def _json_or_none(response: httpx.Response) -> Any:
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _phone_number_id(tenant: TenantConfig) -> str:
    number = tenant.whatsapp.phone_number_id
    if not number:
        raise WhatsAppNotConnectedError(f"bot {tenant.tenant_id!r} has no WhatsApp number")
    return number


async def send(
    tenant: TenantConfig, message: dict, *, client: httpx.AsyncClient | None = None
) -> str:
    """Send one message built by `whatsapp_schema`; return Meta's message id."""
    body = await _request(
        tenant,
        "POST",
        graph_url(_phone_number_id(tenant), "messages"),
        json=message,
        client=client,
    )
    messages = body.get("messages")
    message_id = messages[0].get("id") if isinstance(messages, list) and messages else None
    if not message_id:
        raise WhatsAppSendError(
            f"WhatsApp accepted a send for bot {tenant.tenant_id!r} but returned no message id",
            category="unknown",
        )
    return message_id


async def mark_read_typing(
    tenant: TenantConfig,
    message_id: str,
    *,
    typing: bool = True,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Blue ticks plus "typing…" on the customer's screen, sent before the
    turn starts — WhatsApp's acknowledge-then-act (D3)."""
    await _request(
        tenant,
        "POST",
        graph_url(_phone_number_id(tenant), "messages"),
        json=read_receipt(message_id, typing=typing),
        client=client,
    )


async def download_media(
    tenant: TenantConfig,
    media_id: str,
    *,
    max_bytes: int,
    url: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str]:
    """Fetch an inbound attachment as `(bytes, mime_type)`.

    Uses the webhook's inline `url` when given, otherwise asks Graph for it
    (`GET /{media_id}`). Either way the URL must be on a Meta media host
    before our bearer token is attached, and the body is capped at
    `max_bytes` while streaming, not after.
    """
    mime_type = ""
    if url is None:
        meta = await _request(tenant, "GET", graph_url(media_id), client=client)
        url = meta.get("url")
        mime_type = meta.get("mime_type") or ""
        size = meta.get("file_size")
        if isinstance(size, int) and size > max_bytes:
            raise WhatsAppSendError(
                f"WhatsApp media {media_id} is {size} bytes; the limit is {max_bytes}",
                category="payload",
            )
    if not isinstance(url, str) or not _is_meta_media_url(url):
        raise WhatsAppSendError(
            f"refusing to send credentials to non-Meta media host for bot {tenant.tenant_id!r}",
            category="payload",
        )

    token = await token_for(tenant)
    active = client or _client()
    try:
        async with active.stream(
            "GET", url, headers={"Authorization": f"Bearer {token}"}
        ) as response:
            if response.status_code >= 400:
                raise WhatsAppSendError(
                    f"WhatsApp media download -> {response.status_code} for bot "
                    f"{tenant.tenant_id!r}",
                    category="retry" if response.status_code >= 500 else "unknown",
                    status=response.status_code,
                )
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise WhatsAppSendError(
                        f"WhatsApp media {media_id} exceeded {max_bytes} bytes while downloading",
                        category="payload",
                    )
                chunks.append(chunk)
            mime_type = mime_type or response.headers.get("content-type", "")
    except httpx.TimeoutException as exc:
        raise WhatsAppSendError(
            f"WhatsApp media download timed out ({type(exc).__name__})", category="retry"
        ) from exc
    except httpx.HTTPError as exc:
        raise WhatsAppSendError(
            f"WhatsApp media download failed ({type(exc).__name__}: {exc})", category="retry"
        ) from exc
    return b"".join(chunks), mime_type


def _is_meta_media_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(
        host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _MEDIA_HOST_SUFFIXES
    )


async def number_info(
    tenant: TenantConfig, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """The number's registration, display name, quality and limit tier."""
    return await _request(
        tenant,
        "GET",
        graph_url(_phone_number_id(tenant)),
        params={"fields": NUMBER_INFO_FIELDS},
        client=client,
    )


async def subscribed_apps(
    tenant: TenantConfig, *, client: httpx.AsyncClient | None = None
) -> list[dict[str, Any]]:
    """Apps receiving this bot's webhooks. Every subscribed app gets every
    message, so more than ours here means double replies."""
    account = tenant.whatsapp.messaging_account_id
    if not account:
        raise WhatsAppNotConnectedError(
            f"bot {tenant.tenant_id!r} has no whatsapp.messaging_account_id"
        )
    body = await _request(tenant, "GET", graph_url(account, "subscribed_apps"), client=client)
    data = body.get("data")
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
