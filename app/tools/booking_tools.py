"""Native booking tools — tier 1 (critical path).

Typed, validated, fast. Errors come back as `ERROR: ...` strings rather than
exceptions so the model can recover inside the same conversation instead of
the turn blowing up on the caller.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from app.db.factory import get_store
from app.db.models import JobStatus
from app.tools.booking.base import BookingError, BookingRequest, SlotUnavailableError
from app.tools.booking.reference import find_by_reference, reference_for
from app.tools.context import record_channel_from_config, tenant_from_config
from app.tools.formatting import (
    dial_code_for,
    format_slots,
    normalize_phone,
    parse_iso,
    speakable_datetime,
)
from app.tools.providers import get_booking_provider

logger = logging.getLogger(__name__)

#: How many candidate slots to pull before narrowing to the ones nearest the
#: caller's requested time. Comfortably covers a full day of fine-grained slots
#: so "as late as possible" can reach the last slot of the day, not just the
#: first few after the floor.
_CANDIDATE_LIMIT = 96


@tool(response_format="content_and_artifact")
async def check_availability(
    service: str,
    earliest_iso: str = "",
    config: RunnableConfig = None,
) -> tuple[str, dict]:
    """Find the next available appointment slots for a service.

    Call this before offering any time to the caller — never invent availability.

    `service` is what the caller asked for in their own words (e.g. "panel
    upgrade", "my lights keep flickering"); it is matched against the business's
    service catalogue.

    `earliest_iso` is the time the caller is interested in ("Saturday", "around
    6pm", "as late as you have", "midnight"). Give it in the business's LOCAL
    time as plain ISO-8601 with NO timezone suffix — e.g. `2026-08-01T21:00:00`
    for Saturday night, `2026-08-01T00:00:00` for the start of Saturday. Never
    append a 'Z' or an offset. The tool returns the open slots CLOSEST to that
    time (some may be a little earlier, some later), so ALWAYS call it even when
    the requested time sounds outside opening hours — you'll get the nearest
    real options to offer ("the latest we have that evening is 9:30") instead of
    just telling the caller no. Leave it empty for the soonest available.

    Returns a numbered list of options, each with the `slot_start_iso` value to
    pass to `book_job`.
    """
    tenant = tenant_from_config(config)
    matched = tenant.find_service(service)
    if matched is None:
        catalogue = ", ".join(s.name for s in tenant.services)
        return f"ERROR: no service matches {service!r}. Available services: {catalogue}", {}

    preferred = parse_iso(earliest_iso, tenant.tz) if earliest_iso else None
    if earliest_iso and preferred is None:
        return (
            f"ERROR: could not parse earliest_iso={earliest_iso!r}. Use local ISO-8601.",
            {},
        )

    # Search from the START of the caller's requested day rather than the exact
    # time, so slots a little EARLIER the same day are candidates too. That is
    # what lets "anything late?" surface the nearest evening slot instead of
    # only ever the first slot after the floor. Never earlier than now.
    day_floor = None
    if preferred is not None:
        day_start = preferred.replace(hour=0, minute=0, second=0, microsecond=0)
        day_floor = max(day_start, datetime.now(tenant.tz))

    provider = get_booking_provider(tenant)
    started = time.perf_counter()
    try:
        slots = await provider.check_availability(
            tenant, matched, earliest=day_floor, limit=_CANDIDATE_LIMIT
        )
    except BookingError:
        logger.exception(
            "check_availability failed tenant=%s service=%s", tenant.tenant_id, matched.slug
        )
        return (
            "ERROR: the calendar is not responding right now. Apologise, and offer to take "
            "the caller's details for a callback instead."
        ), {}
    # Attributes turn latency between "the model was slow" and "the booking
    # provider was slow" — Cal.com's own 15s timeout (calcom_timeout_seconds)
    # is the single largest unmeasured span in a turn otherwise (Phase 7 Step 9).
    logger.info(
        "check_availability provider call took %.0fms tenant=%s service=%s",
        (time.perf_counter() - started) * 1000,
        tenant.tenant_id,
        matched.slug,
    )

    if not slots:
        return (
            f"No {matched.name} slots free in the next {tenant.booking.horizon_days} days. "
            "Offer to take the caller's details for a callback."
        ), {}

    keep = tenant.booking.max_slots_returned
    # What the calendar really holds, before narrowing to the handful actually
    # read out. Reported below, because the narrowed list otherwise reads as
    # the whole truth: a caller told "the earliest we have is 12:30, 1, or
    # 1:30" hears "and nothing after that" — on a calendar open until 10pm
    # with sixteen free slots. Reported by an operator comparing the bot
    # against Cal.com and concluding availability was broken; it wasn't, the
    # sentence was.
    total_free = len(slots)
    latest_free = max(slots, key=lambda s: s.start)

    if preferred is not None:
        # Nearest to what they asked for, in either direction; then show them
        # in chronological order so the caller hears "6, 6:30, 7" naturally.
        slots = sorted(slots, key=lambda s: abs(s.start - preferred))[:keep]
        slots.sort(key=lambda s: s.start)
        header = "closest available to that time"
    else:
        slots = slots[:keep]
        header = "next available"

    more = ""
    if total_free > len(slots):
        more = (
            f"\n({total_free - len(slots)} more free after these, through "
            f"{speakable_datetime(latest_free.start, tenant.tz)}. These are a SAMPLE, "
            "not the only times — if none suit, offer another time or day rather than "
            "implying the calendar is full.)"
        )

    text = (
        f"{matched.name} ({matched.duration_minutes} min"
        + (f", ${matched.price_usd:.0f}" if matched.price_usd else "")
        + f") — {header}:\n{format_slots(slots, tenant.tz)}{more}\n"
        f"Offer these to the caller, then call book_job with the chosen slot_start_iso."
    )
    # A widget can render these as quick-reply chips (Phase 5) — the model
    # never sees this, so it can't be coaxed into emitting UI markup as text
    # (the exact failure app/brain/sanitize.py exists to clean up elsewhere).
    artifact = {
        "kind": "slots",
        "service": matched.slug,
        "slots": [
            {"start_iso": slot.start.isoformat(), "label": slot.label(tenant.tz)} for slot in slots
        ],
    }
    return text, artifact


async def _safe_reference(tenant, job) -> str | None:
    """The job's four-digit reference, or `None` if anything at all goes wrong.

    Deliberately swallows every failure. The booking is already made by the
    time this runs — on a real calendar, with the caller waiting — so a
    reference lookup must never be able to turn a successful booking into an
    error. Found live: the store timed out reading `/jobs`, the exception
    escaped `book_job`, and a booking that Cal.com had genuinely accepted
    came back to the model as a failure it would have apologised for.
    """
    if not tenant.booking.reference_ids:
        return None
    try:
        short = await reference_for(get_store(), tenant, job)
    except Exception:
        logger.warning(
            "could not derive a booking reference tenant=%s job=%s — booking stands",
            tenant.tenant_id,
            job.id,
            exc_info=True,
        )
        return None
    if short is None:
        logger.warning(
            "no booking reference available tenant=%s job=%s (date full?)",
            tenant.tenant_id,
            job.id,
        )
    return short


def _reference_line(short: str | None) -> str:
    if not short:
        return ""
    return (
        f" Booking reference {short}. READ THIS NUMBER OUT and tell them to quote it "
        "if they need to change or cancel."
    )


@tool
async def book_job(
    service: str,
    slot_start_iso: str,
    customer_name: str,
    customer_phone: str,
    address: str = "",
    customer_email: str = "",
    notes: str = "",
    config: RunnableConfig = None,
) -> str:
    """Book a confirmed appointment. Only call this once you have every argument.

    `slot_start_iso` must be copied VERBATIM from a `check_availability` result
    (it is already in the business's local time — do not rewrite it, add a 'Z',
    or convert it to UTC). `address` is where the work happens — only ask for it
    if the business needs one.
    `customer_phone` is the number to text the confirmation to. `customer_email`
    is optional; only pass it if the caller volunteers one. `notes` carries
    anything the technician should know.

    Returns the job id — pass it to `send_confirmation`.
    """
    tenant = tenant_from_config(config)
    # Recorded, not behavioural: "whatsapp" for a WhatsApp turn (Phase 9.5).
    channel = record_channel_from_config(config)

    matched = tenant.find_service(service)
    if matched is None:
        catalogue = ", ".join(s.name for s in tenant.services)
        return f"ERROR: no service matches {service!r}. Available services: {catalogue}"

    start = parse_iso(slot_start_iso, tenant.tz)
    if start is None:
        return f"ERROR: could not parse slot_start_iso={slot_start_iso!r}. Use ISO-8601."

    phone = normalize_phone(customer_phone, dial_code_for(tenant))
    if phone is None:
        return "ERROR: customer_phone is not a usable phone number. Ask the caller to repeat it."
    if not customer_name.strip():
        return "ERROR: customer_name is required. Ask the caller for their name."
    if tenant.booking.require_address and not address.strip():
        return "ERROR: address is required. Ask the caller where the work is."

    provider = get_booking_provider(tenant)
    started = time.perf_counter()
    try:
        job = await provider.create_booking(
            tenant,
            BookingRequest(
                service_slug=matched.slug,
                start=start,
                customer_name=customer_name.strip(),
                customer_phone=phone,
                address=address.strip(),
                customer_email=customer_email.strip(),
                notes=notes.strip() or None,
                channel=channel,
            ),
        )
    except SlotUnavailableError as exc:
        return f"ERROR: {exc}. Call check_availability again and offer new times."
    except BookingError:
        logger.exception("booking failed tenant=%s service=%s", tenant.tenant_id, matched.slug)
        return (
            "ERROR: the calendar is not responding. Apologise, take the caller's number, and "
            "tell them someone will call back to confirm. Do NOT say it is booked."
        )
    except Exception:
        logger.exception(
            "unexpected booking failure tenant=%s service=%s", tenant.tenant_id, matched.slug
        )
        return (
            "ERROR: could not complete the booking. Offer a callback instead. "
            "Do NOT say it is booked."
        )
    # See check_availability's matching log line — same rationale.
    logger.info(
        "book_job provider call took %.0fms tenant=%s service=%s",
        (time.perf_counter() - started) * 1000,
        tenant.tenant_id,
        matched.slug,
    )

    logger.info("booked job=%s tenant=%s service=%s", job.id, tenant.tenant_id, job.service_slug)
    where = f" at {job.address}" if job.address else ""

    reference = _reference_line(await _safe_reference(tenant, job))

    return (
        f"BOOKED job_id={job.id} — {job.service_name} for {job.customer_name} on "
        f"{speakable_datetime(job.scheduled_start, tenant.tz)}{where}.{reference} "
        f"Now call send_confirmation with job_id={job.id}, then tell the caller it's confirmed."
    )


async def _resolve_job(tenant, reference: str, when_iso: str, customer_phone: str):
    """Find the one booking the caller means, or explain what's missing.

    Returns `(job, None)` on success and `(None, "ERROR: …")` when the model
    has to go back and ask. Three ways in, because a caller who has lost
    their reference is still a caller with a booking: the reference, the
    date and time, or their phone number.
    """
    store = get_store()
    when = parse_iso(when_iso, tenant.tz) if when_iso.strip() else None

    if reference.strip():
        matches = await find_by_reference(
            store, tenant, reference, on_date=when, horizon_days=tenant.booking.horizon_days
        )
        if not matches:
            return None, (
                f"ERROR: no booking found with reference {reference.strip()}"
                + (f" on {when:%A %d %B}" if when else " in the next few weeks")
                + ". Check the number with the caller, or ask for the date and time instead."
            )
        if len(matches) > 1:
            days = ", ".join(
                f"{job.scheduled_start.astimezone(tenant.tz):%A %d %B}" for job in matches
            )
            return None, (
                f"ERROR: reference {reference.strip()} matches bookings on several days "
                f"({days}) — the same number is reused each date. Ask the caller which day."
            )
        return matches[0], None

    if when is not None:
        window_start = when - timedelta(minutes=1)
        window_end = when + timedelta(minutes=1)
        candidates = [
            job
            for job in await store.alist_jobs(
                tenant.tenant_id, since=window_start, until=window_end
            )
            if job.status == JobStatus.SCHEDULED
        ]
        if customer_phone.strip():
            wanted = normalize_phone(customer_phone, dial_code_for(tenant))
            candidates = [job for job in candidates if job.customer_phone == wanted]
        if len(candidates) == 1:
            return candidates[0], None
        if not candidates:
            return None, (
                "ERROR: no booking found at that time. Ask the caller for their booking "
                "reference, or check the date and time with them."
            )
        return None, (
            "ERROR: more than one booking at that time. Ask the caller for their booking "
            "reference or the name it was booked under."
        )

    return None, (
        "ERROR: need the caller's booking reference, or the date and time of the booking. "
        "Ask them for one."
    )


@tool
async def cancel_booking(
    reference: str = "",
    when_iso: str = "",
    customer_phone: str = "",
    config: RunnableConfig = None,  # type: ignore[assignment]
) -> str:
    """Cancel an existing booking.

    Identify it by the caller's four-digit `reference` where they have one;
    otherwise by `when_iso` (the booked date and time) and optionally
    `customer_phone`. Never guess between two bookings — if this comes back
    asking which one, ask the caller.
    """
    tenant = tenant_from_config(config)
    job, problem = await _resolve_job(tenant, reference, when_iso, customer_phone)
    if problem:
        return problem
    assert job is not None

    if job.status is JobStatus.CANCELLED:
        return (
            f"That booking ({job.service_name} on "
            f"{speakable_datetime(job.scheduled_start, tenant.tz)}) was already cancelled. "
            "Tell the caller, and offer to book a new time."
        )

    provider = get_booking_provider(tenant)
    try:
        cancelled = await provider.cancel(tenant, job.id)
    except BookingError:
        logger.exception("cancel failed tenant=%s job=%s", tenant.tenant_id, job.id)
        return (
            "ERROR: the calendar would not cancel that right now. Apologise, take the "
            "caller's number, and say someone will call back to confirm the cancellation. "
            "Do NOT say it is cancelled."
        )

    logger.info("cancelled job=%s tenant=%s", cancelled.id, tenant.tenant_id)
    return (
        f"CANCELLED — {cancelled.service_name} for {cancelled.customer_name} on "
        f"{speakable_datetime(cancelled.scheduled_start, tenant.tz)} is cancelled. "
        "Confirm that to the caller and offer to rebook if they want another time."
    )


@tool
async def reschedule_booking(
    new_start_iso: str,
    reference: str = "",
    when_iso: str = "",
    customer_phone: str = "",
    config: RunnableConfig = None,  # type: ignore[assignment]
) -> str:
    """Move an existing booking to a new time.

    `new_start_iso` is the new slot — check_availability first, and use a
    `slot_start_iso` it returned. Identify the existing booking the same way
    `cancel_booking` does: by `reference`, or by `when_iso` plus optionally
    `customer_phone`.
    """
    tenant = tenant_from_config(config)
    new_start = parse_iso(new_start_iso, tenant.tz)
    if new_start is None:
        return f"ERROR: could not parse new_start_iso={new_start_iso!r}. Use ISO-8601."

    job, problem = await _resolve_job(tenant, reference, when_iso, customer_phone)
    if problem:
        return problem
    assert job is not None

    if job.status is JobStatus.CANCELLED:
        return (
            "That booking was cancelled, so there is nothing to move. Offer to make a "
            "new booking instead."
        )

    provider = get_booking_provider(tenant)
    try:
        moved = await provider.reschedule(tenant, job.id, new_start)
    except SlotUnavailableError as exc:
        return f"ERROR: {exc}. Call check_availability again and offer the caller new times."
    except BookingError:
        logger.exception("reschedule failed tenant=%s job=%s", tenant.tenant_id, job.id)
        return (
            "ERROR: the calendar would not move that right now. Apologise, take the caller's "
            "number, and say someone will call back. Do NOT say it is moved."
        )

    logger.info(
        "rescheduled job=%s tenant=%s to %s", moved.id, tenant.tenant_id, moved.scheduled_start
    )

    # A reference belongs to a date, so moving to another day means a new
    # number — see app/tools/booking/reference.py. Telling the caller the old
    # one still works would strand them.
    moved_reference = await _safe_reference(tenant, moved)
    reference_line = (
        f" Their new booking reference is {moved_reference} — READ IT OUT."
        if moved_reference
        else ""
    )

    return (
        f"MOVED — {moved.service_name} for {moved.customer_name} is now on "
        f"{speakable_datetime(moved.scheduled_start, tenant.tz)}.{reference_line} "
        "Confirm the new time to the caller."
    )
