"""Per-tenant config loader with a short TTL cache.

Plan §6c: one DB read per cold conversation, not one per turn. Every node and
every tool goes through `get_tenant_config`, so the cache is the only place
that ever touches the repository.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from threading import RLock
from typing import Literal

from langchain_core.runnables import RunnableConfig

from app.config import get_settings
from app.tenancy.models import TenantConfig
from app.tenancy.repository import (
    ChannelDisabledError,
    JsonFileTenantRepository,
    TenantArchivedError,
    TenantNotFoundError,
    TenantRepository,
)

logger = logging.getLogger(__name__)

_lock = RLock()
_repository: TenantRepository | None = None
_cache: dict[str, tuple[float, TenantConfig]] = {}


def get_repository() -> TenantRepository:
    global _repository
    with _lock:
        if _repository is None:
            _repository = JsonFileTenantRepository(get_settings().tenant_data_dir)
        return _repository


def set_repository(repository: TenantRepository | None) -> None:
    """Swap the backing store (Phase 4 Supabase impl, or a test double)."""
    global _repository
    with _lock:
        _repository = repository
        _cache.clear()


def clear_tenant_cache() -> None:
    with _lock:
        _cache.clear()


async def refresh_tenant_repository() -> None:
    """Refresh whatever's currently serving reads, after any write that
    changed Supabase. Duck-typed: json mode's `JsonFileTenantRepository` has
    neither method, so this is a no-op there — exactly right, since
    `content/tenants/*.json` wasn't the thing that changed. Shared by every
    Supabase write across the codebase (`app/tenancy/admin.py`'s
    `save_tenant`/`create_tenant`/`set_tenant_status`/`purge_tenant`, and
    `app/channels/vapi_provisioning.py`'s Supabase-only fallback) — without
    it, a change doesn't appear until the 300s background refresh, which is
    exactly the "phantom edit" class of bug plans/phase8.md documents.
    """
    clear_tenant_cache()
    repository = get_repository()
    refresh = getattr(repository, "refresh", None)
    if refresh is not None:
        await refresh()
    else:
        invalidate = getattr(repository, "invalidate", None)
        if invalidate is not None:
            invalidate()


def get_tenant_config(tenant_id: str) -> TenantConfig:
    """Load a tenant profile, memoised for `TENANT_CACHE_TTL_SECONDS`."""
    ttl = get_settings().tenant_cache_ttl_seconds
    now = time.monotonic()

    with _lock:
        cached = _cache.get(tenant_id)
        if cached and now - cached[0] < ttl:
            return cached[1]

    config = get_repository().get(tenant_id)

    with _lock:
        _cache[tenant_id] = (now, config)
    return config


def tenant_config_from_runnable(tenant_id: str, config: RunnableConfig | None) -> TenantConfig:
    """The config a graph node/tool should reason with for THIS turn —
    almost always `get_tenant_config(tenant_id)` (the shared, live cache),
    except inside a draft-preview conversation (Test Agent's "Preview
    draft" link), where `app/brain/runner.py::stream_turn` has already
    resolved the tenant's current draft and stashed it in
    `RunnableConfig.configurable["tenant_config_override"]` for this one
    thread only.

    Never the shared cache for a draft: that cache is keyed by `tenant_id`
    alone and read by every real caller of this tenant, so writing a draft
    into it would leak an unpublished, unreviewed edit onto a live phone
    call or widget visitor. The override travels through `configurable`
    instead — supplied fresh by `stream_turn` on every turn, never
    persisted by the checkpointer, never reachable from a model argument or
    request body.

    The one function `app/brain/nodes/resolve_tenant.py`, `reason.py`,
    `tools.py` and `app/tools/context.py::tenant_from_config` all call —
    same "both bind sites can't independently drift" reasoning Phase 6/9
    Part C already established for MCP/knowledge tool binding.
    """
    configurable = (config or {}).get("configurable") or {}
    override = configurable.get("tenant_config_override")
    if override is not None:
        return override
    return get_tenant_config(tenant_id)


def _refuse_if_archived(config: TenantConfig) -> None:
    """Every successful resolution below goes through this — a soft-deleted
    (`status: "archived"`, Phase 9 Part B) bot must not answer on any
    channel, no matter how it was addressed (explicit id, assistant id,
    dialled number, or widget key)."""
    if config.status == "archived":
        logger.warning(
            "refusing archived tenant %s — resolved but not serving it", config.tenant_id
        )
        raise TenantArchivedError(f"tenant {config.tenant_id!r} is archived")


def resolve_tenant_id(
    *,
    tenant_id: str | None = None,
    assistant_id: str | None = None,
    phone_number: str | None = None,
    widget_key: str | None = None,
) -> str:
    """Map an inbound identifier to a tenant_id (plan §6a).

    Voice hands us the Vapi assistant id and the dialled number, chat hands us a
    widget key, and the CLI hands us an explicit id. Assistant id wins because
    it is the most specific: one assistant belongs to exactly one tenant, while
    a number could in principle be re-pointed.

    Anything unresolved falls back to the configured default tenant, so a
    single-tenant deployment needs no special-casing.
    """
    if tenant_id:
        config = get_tenant_config(tenant_id)  # validates existence
        _refuse_if_archived(config)
        return tenant_id

    repository = get_repository()
    if assistant_id:
        config = repository.find_by_assistant_id(assistant_id)
        if config:
            _refuse_if_archived(config)
            return config.tenant_id
    if phone_number:
        config = repository.find_by_phone(phone_number)
        if config:
            _refuse_if_archived(config)
            return config.tenant_id
    if widget_key:
        config = repository.find_by_widget_key(widget_key)
        if config:
            _refuse_if_archived(config)
            return config.tenant_id

    # An unknown assistant id is not fatal on its own: a freshly provisioned
    # assistant may not be written back to tenant config yet, and the dialled
    # number is a perfectly good fallback. Only give up when nothing matched.
    if phone_number or widget_key:
        raise TenantNotFoundError(
            f"no tenant matches assistant={assistant_id!r} phone={phone_number!r} "
            f"widget_key={widget_key!r}"
        )

    default_id = get_settings().default_tenant_id
    config = get_tenant_config(default_id)
    _refuse_if_archived(config)
    return default_id


def require_channel_enabled(config: TenantConfig, channel: str) -> None:
    """Phase 9.1 — `channels.chat.enabled` / `channels.voice.enabled`.

    Not folded into `resolve_tenant_id` (unlike `TenantArchivedError`'s
    check): that function has no `channel` argument, since callers resolve
    a tenant before they necessarily know which channel it's for. Called
    explicitly instead, once a channel is known: `app/channels/chat.py`'s
    two endpoints, `app/channels/vapi_llm.py`, and `/test/session`
    (`app/main.py`). Defaults are true/true, so this is a no-op for every
    tenant that hasn't opted out of a channel.

    An unknown channel RAISES rather than passing. It used to map to `None`
    and pass silently, which meant a new adapter that invented its own
    channel name (`"whatsapp"`) would sail past every kill switch. WhatsApp
    is deliberately the brain channel `"chat"` with its own switch
    (`whatsapp.enabled`, checked by `resolve_whatsapp_number`) — see
    plans/phase9.5-whatsapp-deployment.md D1.
    """
    toggles = {"chat": config.channels.chat, "voice": config.channels.voice}
    if channel not in toggles:
        raise ValueError(f"unknown channel {channel!r}; expected one of {sorted(toggles)}")
    toggle = toggles[channel]
    if not toggle.enabled:
        logger.warning(
            "refusing tenant %s on channel=%s — channel disabled", config.tenant_id, channel
        )
        raise ChannelDisabledError(f"tenant {config.tenant_id!r} has channel {channel!r} disabled")


@dataclass(frozen=True)
class WhatsAppRoute:
    """Which bot a WhatsApp number belongs to, and how it answers there.

    `kind == "moved"` means the number is in that bot's
    `whatsapp.previous_phone_number_ids` (Option A → B, path B1): the bot
    answers with a fixed "we've moved" reply, never a model turn.
    """

    tenant: TenantConfig
    kind: Literal["live", "moved"]


def resolve_whatsapp_number(phone_number_id: str) -> WhatsAppRoute:
    """Map Meta's `metadata.phone_number_id` to the bot that owns it.

    Phase 9.5. Built on the repository protocol's own `list_ids()`/`get()`
    rather than a new `find_by_*` method, so every repository — and every
    test double of one — supports it with no change.

    Fails closed, because a number answered by the wrong bot is a
    cross-tenant leak:

    * exactly one bot has it live → that bot (a bot still forwarding it as a
      *previous* number is ignored: reassigning a retired number is
      legitimate, and the new owner wins);
    * no live owner and exactly one bot forwarding it → that bot, "moved";
    * two live owners, or no live owner and two forwarders → refused, logged
      at ERROR. The admin save path refuses to create the first case
      (`app/tenancy/admin.py`); this is the backstop for config written some
      other way.

    Raises `TenantNotFoundError` (unknown or ambiguous), `TenantArchivedError`
    or `ChannelDisabledError` (`whatsapp.enabled` is false) — the same
    exception family every other resolver raises, so a caller needs one
    `except TenantNotFoundError`.
    """
    repository = get_repository()
    live: list[TenantConfig] = []
    moved: list[TenantConfig] = []
    for tenant_id in repository.list_ids():
        config = repository.get(tenant_id)
        kind = config.whatsapp.routes(phone_number_id)
        if kind == "live":
            live.append(config)
        elif kind == "moved":
            moved.append(config)

    if len(live) > 1 or (not live and len(moved) > 1):
        owners = sorted(c.tenant_id for c in (live if len(live) > 1 else moved))
        logger.error(
            "WhatsApp number %s is claimed by more than one bot %s — refusing to route it",
            phone_number_id,
            owners,
        )
        raise TenantNotFoundError(f"WhatsApp number {phone_number_id} is ambiguous")
    if live:
        config, kind = live[0], "live"
    elif moved:
        config, kind = moved[0], "moved"
    else:
        raise TenantNotFoundError(f"no bot answers WhatsApp number {phone_number_id}")

    _refuse_if_archived(config)
    if not config.whatsapp.enabled:
        logger.warning(
            "refusing tenant %s on WhatsApp number %s — whatsapp disabled",
            config.tenant_id,
            phone_number_id,
        )
        raise ChannelDisabledError(f"tenant {config.tenant_id!r} has WhatsApp disabled")
    return WhatsAppRoute(tenant=config, kind=kind)
