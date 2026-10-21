"""Keeping every bot's per-turn caches warm, ahead of their TTLs.

Found live on WhatsApp (2026-10-04): a "Hi" took ~12s, ~10s of it cold caches
(a 3.2s MCP reload, a 7.2s Cal.com schedule read). Every cache involved lives
5 minutes, so before this the first message after any pause paid it again.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

import pytest

import app.brain.warmup as warmup
import app.mcp.client as mcp_client
import app.tools.booking.mcp_calcom as mcp_calcom
from app.config import reset_settings_cache
from app.tenancy import loader
from app.tenancy.repository import TenantNotFoundError

# --- the loop ---------------------------------------------------------------------


class _Repo:
    def __init__(self, *tenants):
        self._tenants = {t.tenant_id: t for t in tenants}

    def get(self, tenant_id):
        try:
            return self._tenants[tenant_id]
        except KeyError:
            raise TenantNotFoundError(tenant_id) from None

    def list_ids(self):
        return [*sorted(self._tenants), "broken-bot"]

    def find_by_phone(self, _):
        return None

    def find_by_widget_key(self, _):
        return None

    def find_by_assistant_id(self, _):
        return None


async def test_the_loop_fills_then_refreshes_ahead_every_active_bot(hotel, northside, monkeypatch):
    archived = northside.model_copy(update={"tenant_id": "old-bot", "status": "archived"})
    loader.set_repository(_Repo(hotel, northside, archived))
    calls: list[tuple[str, float | None]] = []

    async def _warm(tenant, *, max_age=None):
        calls.append((tenant.tenant_id, max_age))
        if tenant.tenant_id == "hotel-mzv":
            raise RuntimeError("one bot failing never stops the loop")

    monkeypatch.setattr(warmup, "warm_tenant", _warm)
    task = asyncio.create_task(warmup.keep_warm_loop(0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    bots = {tenant_id for tenant_id, _ in calls}
    assert bots == {"hotel-mzv", "northside-plumbing"}, "archived and broken bots are skipped"
    first_pass = calls[:2]
    assert all(max_age is None for _, max_age in first_pass), "the first pass fills cold caches"
    later = [max_age for _, max_age in calls[2:]]
    assert later and all(max_age == pytest.approx(150.0) for max_age in later), (
        "later passes refresh anything older than half the 300s TTL"
    )


async def test_the_default_interval_renews_caches_before_they_expire(caplog, monkeypatch):
    """Found live (2026-10-04): the defaults themselves tripped the loop's own
    "interval too long" warning at boot. An entry that just misses a pass is
    renewed one interval plus one pass later; the defaults must leave room."""
    from app.config import Settings

    settings = Settings(_env_file=None)
    shortest = min(
        settings.mcp_tool_cache_ttl_seconds, settings.calcom_mcp_session_cache_ttl_seconds
    )
    interval = Settings.model_fields["keep_warm_interval_seconds"].default
    assert shortest * 0.5 + interval + 20 < shortest, "20s of headroom for one pass"

    loader.set_repository(_Repo())
    with caplog.at_level("WARNING", logger="app.brain.warmup"):
        task = asyncio.create_task(warmup.keep_warm_loop(interval))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not [r for r in caplog.records if "too long" in r.getMessage()]


async def test_warm_tenant_renews_the_calcom_session_only_for_mcp_calcom_bots(
    hotel, northside, monkeypatch
):
    renewed: list[str] = []

    async def _keep(tenant_id, *, max_age):
        renewed.append(tenant_id)

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr(mcp_calcom, "keep_session_warm", _keep)
    monkeypatch.setattr(mcp_client, "load_mcp_tools", _nothing)
    import app.tools.booking.schedule as schedule

    monkeypatch.setattr(schedule, "availability_schedule_for", _nothing)
    on_mcp = hotel.model_copy(
        update={"booking": hotel.booking.model_copy(update={"provider": "mcp_calcom"})}
    )
    on_stub = northside
    await warmup.warm_tenant(on_mcp, max_age=180)
    await warmup.warm_tenant(on_stub, max_age=180)
    assert renewed == ["hotel-mzv"]


# --- refresh-ahead on the MCP tool list ---------------------------------------------


async def test_max_age_reloads_a_cached_tool_list_before_its_ttl(hotel, monkeypatch):
    monkeypatch.setenv("MCP_ENABLED", "true")
    reset_settings_cache()
    loads: list[int] = []

    async def _servers(_tenant, client=None):
        return ["server"]

    async def _connections(_tenant_id, _servers):
        return {"server": {"url": "https://mcp.example.com"}}

    async def _fresh(_tenant_id, _servers, _connections):
        loads.append(1)
        return []

    monkeypatch.setattr(mcp_client, "servers_for", _servers)
    monkeypatch.setattr(mcp_client, "_build_connections", _connections)
    monkeypatch.setattr(mcp_client, "_load_fresh", _fresh)

    await mcp_client.load_mcp_tools(hotel)
    await mcp_client.load_mcp_tools(hotel)
    assert len(loads) == 1, "a customer turn uses the cached list"
    await mcp_client.load_mcp_tools(hotel, max_age=0)
    assert len(loads) == 2, "keep-warm reloads it ahead of the TTL"
    reset_settings_cache()


# --- renewing the Cal.com session without breaking an in-flight call -----------------


class _FakeSession:
    def __init__(self, n):
        self.n = n
        self.closed = False


@pytest.fixture
def fake_calcom(monkeypatch):
    opened: list[_FakeSession] = []

    @asynccontextmanager
    async def _connector(_connection):
        session = _FakeSession(len(opened))
        opened.append(session)
        try:
            yield session
        finally:
            session.closed = True

    async def _connection_for(_tenant_id, _settings):
        return {"url": "https://mcp.cal.com/mcp", "headers": {"Authorization": "Bearer x"}}

    monkeypatch.setattr(mcp_calcom, "_default_connector", _connector)
    monkeypatch.setattr(mcp_calcom, "_connection_for", _connection_for)
    monkeypatch.setattr(mcp_calcom, "_RETIRE_GRACE_SECONDS", 0.05)
    mcp_calcom.reset_session_cache()
    yield opened
    mcp_calcom.reset_session_cache()


async def test_a_session_is_opened_when_missing_and_left_alone_while_young(fake_calcom):
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=180)
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=180)
    assert len(fake_calcom) == 1


async def test_renewing_retires_the_old_session_after_a_grace_period_not_mid_call(
    fake_calcom,
):
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=180)
    (first,) = fake_calcom
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=0)  # force a renewal
    second = fake_calcom[1]
    assert mcp_calcom._session_cache["hotel-mzv"][3] is second
    assert first.closed is False, "a turn may still be mid-call on the old session"
    await asyncio.sleep(0.15)
    assert first.closed is True, "...but it is closed once the grace period passes"
    await mcp_calcom.aclose_calcom_mcp_sessions()
    assert second.closed is True


async def test_shutdown_closes_sessions_still_in_their_grace_period(fake_calcom, monkeypatch):
    monkeypatch.setattr(mcp_calcom, "_RETIRE_GRACE_SECONDS", 60)
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=180)
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=0)
    first = fake_calcom[0]
    started = time.monotonic()
    await mcp_calcom.aclose_calcom_mcp_sessions()
    assert first.closed is True
    assert time.monotonic() - started < 5, "shutdown never waits out a 60s grace period"


async def test_a_failed_renewal_keeps_the_working_session(fake_calcom, monkeypatch):
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=180)
    (first,) = fake_calcom

    async def _down(_tenant_id, _settings):
        raise mcp_calcom.BookingError("calendar unreachable")

    monkeypatch.setattr(mcp_calcom, "_connection_for", _down)
    await mcp_calcom.keep_session_warm("hotel-mzv", max_age=0)  # never raises
    assert mcp_calcom._session_cache["hotel-mzv"][3] is first
    assert first.closed is False


# --- the Gemini thinking switch ------------------------------------------------------


@pytest.mark.parametrize("level", [None, "minimal"])
def test_the_thinking_level_reaches_gemini_only_when_set(monkeypatch, level):
    pytest.importorskip("langchain_google_genai")
    from app.brain import llm

    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("GOOGLE_THINKING_LEVEL", level or "")
    reset_settings_cache()
    llm._build_llm.cache_clear()
    try:
        model = llm._build_llm("google")
        assert model.thinking_level == level
    finally:
        llm._build_llm.cache_clear()
        reset_settings_cache()


async def test_a_bot_with_no_calendar_has_no_hours_and_nothing_to_warn_about(northside, caplog):
    """Phase 9.6 made "no calendar" the default for new bots. Keep-warm asks every
    active bot for its hours, and asking a bot with no provider used to log a
    NotImplementedError WARNING per bot every cache cycle."""
    from app.tools.booking.schedule import availability_schedule_for

    no_calendar = northside.model_copy(
        update={"booking": northside.booking.model_copy(update={"provider": "none"})}
    )
    with caplog.at_level("WARNING"):
        assert await availability_schedule_for(no_calendar) is None
        await warmup.warm_tenant(no_calendar)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


# --- a server that stays down is reported once, not every pass -----------------------


def test_a_recurring_failure_is_one_warning_then_debug_until_it_recovers(caplog):
    import logging

    from app import log_once

    log = logging.getLogger("tests.log_once")
    with caplog.at_level("DEBUG", logger="tests.log_once"):
        for _ in range(3):
            log_once.failed(log, "bot/demo", "demo is down (%s)", "ConnectError")
        log_once.recovered(log, "bot/demo", "demo is back")
        log_once.recovered(log, "bot/demo", "demo is back")  # nothing to report twice
        log_once.failed(log, "bot/demo", "demo is down (%s)", "ConnectError")
    levels = [r.levelname for r in caplog.records]
    assert levels == ["WARNING", "DEBUG", "DEBUG", "INFO", "WARNING"]


def test_the_cause_is_the_real_error_not_the_task_group_wrapper():
    from app.log_once import cause

    wrapped = ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("refused")])
    assert cause(wrapped) == "ConnectionError: refused"


async def test_an_unreachable_mcp_server_warns_once_across_reloads(hotel, monkeypatch, caplog):
    monkeypatch.setenv("MCP_ENABLED", "true")
    reset_settings_cache()

    class _Server:
        name = "demo"
        tool_allowlist = ()

    async def _servers(_tenant, client=None):
        return [_Server()]

    async def _connections(_tenant_id, _servers):
        return {"demo": {"transport": "streamable_http", "url": "http://127.0.0.1:9/mcp"}}

    class _Down:
        def __init__(self, *_a, **_k):
            pass

        async def get_tools(self, server_name):
            raise ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("refused")])

    import langchain_mcp_adapters.client as adapters

    monkeypatch.setattr(mcp_client, "servers_for", _servers)
    monkeypatch.setattr(mcp_client, "_build_connections", _connections)
    monkeypatch.setattr(adapters, "MultiServerMCPClient", _Down)
    with caplog.at_level("WARNING", logger="app.mcp.client"):
        for _ in range(3):
            await mcp_client.load_mcp_tools(hotel, max_age=0)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "ConnectionError: refused" in warnings[0].getMessage()
    assert not warnings[0].exc_info, "no traceback for a server that is simply down"
    reset_settings_cache()


# --- warming several bots at a time --------------------------------------------------


def _bots(template, *ids):
    return [template.model_copy(update={"tenant_id": tenant_id}) for tenant_id in ids]


async def _run_loop_for(seconds, **kwargs):
    task = asyncio.create_task(warmup.keep_warm_loop(**kwargs))
    await asyncio.sleep(seconds)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_bots_are_warmed_concurrently_but_never_more_than_the_cap(northside, monkeypatch):
    """One at a time made a round as long as all the bots' warm-ups added up."""
    loader.set_repository(_Repo(*_bots(northside, "a", "b", "c", "d", "e", "f")))
    running, most, done = 0, 0, []
    release = asyncio.Event()

    async def _warm(tenant, *, max_age=None):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await release.wait()
        running -= 1
        done.append(tenant.tenant_id)

    monkeypatch.setattr(warmup, "warm_tenant", _warm)
    task = asyncio.create_task(warmup.keep_warm_loop(30, concurrency=2))
    await asyncio.sleep(0.05)
    assert most == 2, "two bots at once, not one, and not all six"
    release.set()
    for _ in range(100):
        if len(done) == 6:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(done) == ["a", "b", "c", "d", "e", "f"]


async def test_a_hung_bot_never_stops_the_others_being_refreshed(northside, monkeypatch):
    loader.set_repository(_Repo(*_bots(northside, "stuck", "fine-1", "fine-2")))
    calls: list[str] = []
    stuck_cancelled = asyncio.Event()

    async def _warm(tenant, *, max_age=None):
        calls.append(tenant.tenant_id)
        if tenant.tenant_id == "stuck":
            try:
                await asyncio.Event().wait()  # an MCP server that never answers
            finally:
                stuck_cancelled.set()

    monkeypatch.setattr(warmup, "warm_tenant", _warm)
    await _run_loop_for(0.2, interval=0.02, concurrency=4)
    assert calls.count("stuck") == 1, "still running, so never restarted on top of itself"
    assert calls.count("fine-1") >= 3 and calls.count("fine-2") >= 3
    assert stuck_cancelled.is_set(), "shutdown cancels a warm-up still in flight"
