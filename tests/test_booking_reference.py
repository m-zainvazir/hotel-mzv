"""Four-digit booking references, and the cancel/reschedule tools on them."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.db.memory_store import InMemoryStore
from app.db.models import Job, JobStatus
from app.tools.booking.reference import FIRST_REFERENCE, find_by_reference, reference_for
from app.tools.booking.stub import StubBookingProvider
from app.tools.booking_tools import book_job, cancel_booking, reschedule_booking
from app.tools.providers import set_booking_provider
from tests.conftest import tool_config


def make_job(hotel, *, when: datetime, name: str, created: datetime, status=JobStatus.SCHEDULED):
    return Job(
        tenant_id=hotel.tenant_id,
        customer_name=name,
        customer_phone="+923001234567",
        address="",
        service_slug="room-reservation",
        service_name="Room reservation",
        scheduled_start=when,
        scheduled_end=when + timedelta(minutes=30),
        status=status,
        created_at=created,
    )


@pytest.fixture
def store():
    return InMemoryStore()


def at(hotel, *, day_offset: int, hour: int) -> datetime:
    base = datetime.now(hotel.tz) + timedelta(days=day_offset)
    return base.replace(hour=hour, minute=0, second=0, microsecond=0)


async def test_the_first_booking_of_a_date_is_1000(hotel, store):
    job = store.add(make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="A", created=_t(0)))
    assert await reference_for(store, hotel, job) == "1000"


async def test_numbers_run_in_booking_order_not_appointment_order(hotel, store):
    """The order they were *taken*, not the order they sit in the diary —
    otherwise a caller's number would change the moment someone books an
    earlier slot on the same day."""
    late = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=18), name="First", created=_t(0))
    )
    early = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=9), name="Second", created=_t(1))
    )

    assert await reference_for(store, hotel, late) == "1000"
    assert await reference_for(store, hotel, early) == "1001"


async def test_every_date_starts_again_at_1000(hotel, store):
    tomorrow = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="A", created=_t(0))
    )
    day_after = store.add(
        make_job(hotel, when=at(hotel, day_offset=2, hour=10), name="B", created=_t(1))
    )

    assert await reference_for(store, hotel, tomorrow) == "1000"
    assert await reference_for(store, hotel, day_after) == "1000"


async def test_a_cancelled_booking_keeps_its_number(hotel, store):
    """Renumbering live bookings when one is cancelled would slide 1002 onto
    a number its caller was never given. A gap is the lesser evil."""
    first = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=9), name="A", created=_t(0))
    )
    second = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="B", created=_t(1))
    )
    third = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=11), name="C", created=_t(2))
    )

    store.update(second.model_copy(update={"status": JobStatus.CANCELLED}))

    assert await reference_for(store, hotel, first) == "1000"
    assert await reference_for(store, hotel, third) == "1002"


async def test_find_by_reference_returns_the_right_booking(hotel, store):
    store.add(make_job(hotel, when=at(hotel, day_offset=1, hour=9), name="A", created=_t(0)))
    wanted = store.add(
        make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="B", created=_t(1))
    )

    found = await find_by_reference(store, hotel, "1001")
    assert [job.id for job in found] == [wanted.id]


async def test_the_same_number_on_two_dates_comes_back_as_both(hotel, store):
    """By design the digits repeat each date, so the caller has to say which
    day — the tool must surface the ambiguity rather than pick one."""
    store.add(make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="A", created=_t(0)))
    store.add(make_job(hotel, when=at(hotel, day_offset=2, hour=10), name="B", created=_t(1)))

    found = await find_by_reference(store, hotel, "1000")
    assert len(found) == 2

    narrowed = await find_by_reference(
        store, hotel, "1000", on_date=at(hotel, day_offset=2, hour=0)
    )
    assert len(narrowed) == 1


async def test_a_reference_survives_being_read_back_with_spaces(hotel, store):
    job = store.add(make_job(hotel, when=at(hotel, day_offset=1, hour=10), name="A", created=_t(0)))
    found = await find_by_reference(store, hotel, " 1 0 0 0 ")
    assert [j.id for j in found] == [job.id]


def _t(offset_seconds: int) -> datetime:
    from datetime import UTC

    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=offset_seconds)


# --- the tools ---------------------------------------------------------------


@pytest.fixture
def booked(hotel, override_tenant, isolated_runtime):
    """A tenant with references on, and a real booking made through the tool."""
    override_tenant(
        hotel.model_copy(
            update={"booking": hotel.booking.model_copy(update={"reference_ids": True})}
        )
    )
    set_booking_provider(hotel.tenant_id, StubBookingProvider())
    return hotel


async def test_booking_hands_back_a_reference_when_enabled(booked, hotel):
    from app.tools.booking_tools import check_availability

    slots = await check_availability.ainvoke(
        {"service": "room-reservation"}, config=tool_config(hotel.tenant_id)
    )
    slot = slots.split("slot_start_iso=")[1].split(")")[0]

    result = await book_job.ainvoke(
        {
            "service": "room-reservation",
            "slot_start_iso": slot,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
        },
        config=tool_config(hotel.tenant_id),
    )

    assert "Booking reference 1000" in result, result
    assert "READ THIS NUMBER OUT" in result


async def test_a_bot_without_references_never_mentions_one(hotel, override_tenant):
    from app.tools.booking_tools import check_availability

    # Built explicitly, never leaning on what hotel-mzv.json happens to say
    # today — the exact trap CLAUDE.md records six tests falling into over
    # `allow_warm_transfer`. hotel-mzv now ships `reference_ids: true`.
    override_tenant(
        hotel.model_copy(
            update={"booking": hotel.booking.model_copy(update={"reference_ids": False})}
        )
    )
    set_booking_provider(hotel.tenant_id, StubBookingProvider())
    slots = await check_availability.ainvoke(
        {"service": "room-reservation"}, config=tool_config(hotel.tenant_id)
    )
    slot = slots.split("slot_start_iso=")[1].split(")")[0]

    result = await book_job.ainvoke(
        {
            "service": "room-reservation",
            "slot_start_iso": slot,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
        },
        config=tool_config(hotel.tenant_id),
    )

    assert "reference" not in result.lower()


async def test_cancel_by_reference(booked, hotel):
    from app.db.factory import get_store
    from app.tools.booking_tools import check_availability

    slots = await check_availability.ainvoke(
        {"service": "room-reservation"}, config=tool_config(hotel.tenant_id)
    )
    slot = slots.split("slot_start_iso=")[1].split(")")[0]
    await book_job.ainvoke(
        {
            "service": "room-reservation",
            "slot_start_iso": slot,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
        },
        config=tool_config(hotel.tenant_id),
    )

    result = await cancel_booking.ainvoke(
        {"reference": "1000"}, config=tool_config(hotel.tenant_id)
    )

    assert result.startswith("CANCELLED"), result
    jobs = get_store().list_jobs(hotel.tenant_id)
    assert [job.status for job in jobs] == [JobStatus.CANCELLED]


async def test_cancelling_an_unknown_reference_asks_rather_than_guesses(booked, hotel):
    result = await cancel_booking.ainvoke(
        {"reference": "4321"}, config=tool_config(hotel.tenant_id)
    )
    assert result.startswith("ERROR")
    assert "4321" in result


async def test_cancel_with_nothing_to_identify_it_asks_for_more(booked, hotel):
    result = await cancel_booking.ainvoke({}, config=tool_config(hotel.tenant_id))
    assert result.startswith("ERROR")
    assert "reference" in result


async def test_reschedule_moves_the_booking_and_reissues_the_reference(booked, hotel):
    from app.tools.booking_tools import check_availability

    slots = await check_availability.ainvoke(
        {"service": "room-reservation"}, config=tool_config(hotel.tenant_id)
    )
    first, second = slots.split("slot_start_iso=")[1].split(")")[0], None
    parts = slots.split("slot_start_iso=")
    second = parts[2].split(")")[0]

    await book_job.ainvoke(
        {
            "service": "room-reservation",
            "slot_start_iso": first,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
        },
        config=tool_config(hotel.tenant_id),
    )

    result = await reschedule_booking.ainvoke(
        {"reference": "1000", "new_start_iso": second}, config=tool_config(hotel.tenant_id)
    )

    assert result.startswith("MOVED"), result
    assert "new booking reference" in result


async def test_cancelling_twice_says_so_instead_of_erroring(booked, hotel):
    from app.tools.booking_tools import check_availability

    slots = await check_availability.ainvoke(
        {"service": "room-reservation"}, config=tool_config(hotel.tenant_id)
    )
    slot = slots.split("slot_start_iso=")[1].split(")")[0]
    await book_job.ainvoke(
        {
            "service": "room-reservation",
            "slot_start_iso": slot,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
        },
        config=tool_config(hotel.tenant_id),
    )
    await cancel_booking.ainvoke({"reference": "1000"}, config=tool_config(hotel.tenant_id))

    again = await cancel_booking.ainvoke({"reference": "1000"}, config=tool_config(hotel.tenant_id))

    assert "already cancelled" in again
    assert not again.startswith("ERROR")


def test_both_tools_are_bound_on_every_channel(hotel):
    """A caller who can book and not cancel has half a receptionist."""
    from app.tools.registry import native_tools_for

    for channel in ("chat", "voice"):
        names = {tool.name for tool in native_tools_for(hotel, channel)}
        assert {"cancel_booking", "reschedule_booking"} <= names, channel


def test_the_reference_starts_where_the_constant_says():
    assert FIRST_REFERENCE == 1000


# --- universal by default ----------------------------------------------------


def test_every_bot_gets_references_unless_it_opts_out():
    """Asked for explicitly: on for every bot that exists and every bot made
    later, not just the one it was built for."""
    from app.tenancy.models import BookingSettings

    assert BookingSettings().reference_ids is True


def test_every_shipped_template_inherits_references(tmp_path):
    """A bot created from a template in the panel must get them too — the
    templates don't mention the field, so this is really a guard that none
    of them ever sets it to false by accident."""
    import json
    from pathlib import Path

    from app.tenancy.models import TenantConfig

    templates = sorted(Path("content/templates").glob("*.json"))
    assert templates, "no templates found"
    for path in templates:
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.setdefault("tenant_id", "probe-bot")
        config = TenantConfig.model_validate(raw)
        assert config.booking.reference_ids is True, path.name


async def test_the_stub_provider_issues_references_too(northside, override_tenant):
    """The number comes from our own `jobs` rows, never from a calendar, so
    it is provider-independent by construction — there is no "compatible
    booking service" subset to gate on. northside-plumbing is on the stub."""
    from app.tools.booking.stub import StubBookingProvider
    from app.tools.booking_tools import check_availability
    from app.tools.providers import set_booking_provider

    assert northside.booking.provider == "stub"
    override_tenant(northside)
    set_booking_provider(northside.tenant_id, StubBookingProvider())

    slots = await check_availability.ainvoke(
        {"service": northside.services[0].slug}, config=tool_config(northside.tenant_id)
    )
    slot = slots.split("slot_start_iso=")[1].split(")")[0]
    result = await book_job.ainvoke(
        {
            "service": northside.services[0].slug,
            "slot_start_iso": slot,
            "customer_name": "Zain",
            "customer_phone": "03001234567",
            "address": "12 Example Street",
        },
        config=tool_config(northside.tenant_id),
    )

    assert "Booking reference 1000" in result, result
