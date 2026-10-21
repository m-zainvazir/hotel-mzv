"""Warm a tenant's per-turn caches before the first turn needs them.

`reason` reads two things before the model sees a word: the tenant's MCP tool
list (`app/mcp/client.py`) and its opening hours (`app/tools/booking/schedule.py`).
Both are cached, and both are expensive cold — measured live on
harbor-view-suites: ~1.9s to connect the Supabase MCP server and list its
tools, ~6.6s for Cal.com's schedule over MCP. Paid on the first turn, that is
eight seconds of silence before a caller hears anything.

A channel that knows a conversation is about to start (the voice socket
opening, the chat widget's handshake) calls `warm_tenant` in the background,
so the cost lands while the visitor is still reading the page.

That only covers a conversation's FIRST turn, and only on a channel with a
handshake. Every one of these caches expires after 5 minutes, so the first
message after any pause paid the whole cold cost again — measured live on
WhatsApp (2026-10-04): a "Hi" took ~12s, ~10s of it a 3.2s MCP reload (an
unreachable configured server) plus a 7.2s Cal.com schedule read. WhatsApp
has no handshake at all, and a phone call's first turn is just as exposed.
`keep_warm_loop` therefore refreshes every active bot's caches AHEAD of their
TTL, so no customer turn — on any channel, for any bot, present or future —
ever lands on a cold one.

Never raises, and never blocks its caller: both underlying loaders already
degrade to "nothing" on failure, which is the right outcome here too.
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.tenancy.models import TenantConfig

logger = logging.getLogger(__name__)

#: Strong references to running warm-ups: the event loop only keeps weak ones,
#: and a fire-and-forget task with no other owner can be garbage-collected
#: mid-flight.
_running: set[asyncio.Task] = set()


def schedule_warmup(tenant: TenantConfig) -> None:
    """Start `warm_tenant` in the background; return immediately."""
    try:
        task = asyncio.get_running_loop().create_task(warm_tenant(tenant))
    except RuntimeError:  # no running loop
        return
    _running.add(task)
    task.add_done_callback(_running.discard)


async def warm_tenant(tenant: TenantConfig, *, max_age: float | None = None) -> None:
    """Fill (or, with `max_age`, refresh ahead) this bot's per-turn caches.

    `max_age` is the keep-warm loop's refresh-ahead: any cached entry older
    than that is reloaded now, while nobody is waiting on it.
    """
    # Function-level imports: app.mcp / app.tools sit on the same import
    # cycle app/brain/nodes/reason.py documents for its own schedule import.
    from app.mcp.client import load_mcp_tools
    from app.tools.booking.mcp_calcom import keep_session_warm
    from app.tools.booking.schedule import availability_schedule_for

    started = time.perf_counter()
    jobs = {
        "mcp_tools": load_mcp_tools(tenant, max_age=max_age),
        # Stale-while-revalidate already: an expired entry is served at once
        # and refreshed in the background, so a plain read keeps it current.
        "schedule": availability_schedule_for(tenant),
    }
    if tenant.booking.provider == "mcp_calcom":
        # The booking path's own session (handshake + OAuth token fetch,
        # several seconds cold), separate from the schedule read above.
        jobs["calcom_session"] = keep_session_warm(
            tenant.tenant_id, max_age=max_age if max_age is not None else float("inf")
        )
    results = await asyncio.gather(*jobs.values(), return_exceptions=True)
    for name, result in zip(jobs, results, strict=True):
        if isinstance(result, BaseException):
            logger.warning(
                "warm-up %s failed tenant=%s: %s: %s",
                name,
                tenant.tenant_id,
                type(result).__name__,
                result,
            )
    # DEBUG: keep-warm runs this for every bot every couple of minutes; the
    # loop prints one summary line instead (`keep_warm_loop`).
    logger.debug(
        "warmed tenant=%s in %.0fms", tenant.tenant_id, (time.perf_counter() - started) * 1000
    )


async def keep_warm_loop(interval: float, *, concurrency: int | None = None) -> None:
    """Every `interval` seconds, refresh every active bot's caches ahead of
    their TTL. Runs for the life of the process (started and cancelled by
    `app/main.py`'s lifespan). Never raises.

    Refresh-ahead age is half the shortest cache TTL, and a round starts every
    `interval` seconds however long the last one took, so an entry is renewed
    by roughly half the TTL + `interval` + the time a bot waits for its turn:
    ~270s plus seconds against the 300s defaults.

    Bots are warmed `KEEP_WARM_CONCURRENCY` at a time. One at a time (the
    first version) made a round's length the SUM of every bot's warm-up — 14s
    for six bots on 2026-10-04, two of them 13s together — so each new bot
    with slow MCP servers ate into the ~30s of headroom until caches expired
    again. Unbounded would stampede every MCP server and Cal.com at once on
    the one event loop customers' turns share; a small cap is neither.

    A bot still warming when its next round comes is left alone, not
    restarted, and doesn't hold up the rest — one hung server never stops the
    other bots being refreshed.
    """
    # Function-level imports, like `warm_tenant`'s.
    from app import log_once
    from app.config import get_settings
    from app.tenancy.loader import get_repository

    settings = get_settings()
    shortest_ttl = min(
        settings.mcp_tool_cache_ttl_seconds, settings.calcom_mcp_session_cache_ttl_seconds
    )
    max_age = shortest_ttl * 0.5
    if interval >= shortest_ttl - max_age:
        logger.warning(
            "keep-warm interval %.0fs is too long to renew %.0fs caches ahead of expiry",
            interval,
            shortest_ttl,
        )
    limit = max(1, concurrency or settings.keep_warm_concurrency)
    gate = asyncio.Semaphore(limit)
    in_flight: dict[str, asyncio.Task] = {}

    async def _warm_one(tenant: TenantConfig, age: float | None) -> None:
        async with gate:
            try:
                await warm_tenant(tenant, max_age=age)
            except Exception:  # noqa: BLE001 — one bot failing never stops the loop
                logger.exception("keep-warm failed for tenant=%s", tenant.tenant_id)

    first = True
    try:
        while True:
            round_started = time.perf_counter()
            started: list[asyncio.Task] = []
            repository = get_repository()
            for tenant_id in repository.list_ids():
                try:
                    tenant = repository.get(tenant_id)
                except Exception:  # noqa: BLE001 — one bad config never stops the loop
                    continue
                if tenant.status != "active":
                    continue
                running = in_flight.get(tenant_id)
                if running is not None and not running.done():
                    log_once.failed(
                        logger,
                        f"keep-warm:{tenant_id}",
                        "keep-warm for %s is still running from the last round, skipping it",
                        tenant_id,
                    )
                    continue
                log_once.recovered(
                    logger, f"keep-warm:{tenant_id}", "keep-warm for %s caught up", tenant_id
                )
                # The first round fills cold caches; later rounds refresh ahead.
                task = asyncio.create_task(_warm_one(tenant, None if first else max_age))
                in_flight[tenant_id] = task
                started.append(task)
            if started:
                await asyncio.wait(started, timeout=interval)
            if first:
                logger.info(
                    "keep-warm: %d of %d bot(s) warmed in %.1fs, %d at a time, every %.0fs",
                    sum(task.done() for task in started),
                    len(started),
                    time.perf_counter() - round_started,
                    limit,
                    interval,
                )
            first = False
            await asyncio.sleep(max(0.0, interval - (time.perf_counter() - round_started)))
    finally:
        pending = [task for task in in_flight.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
