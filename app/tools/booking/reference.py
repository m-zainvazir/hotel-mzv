"""Short booking references a caller can actually repeat down a phone.

`job_17e08c9926` is the right identifier for a database and the wrong one
for a human being: nobody reads a hex suffix back to a receptionist. A
reference here is four digits, restarting at 1000 for each date — the first
booking held for Tuesday is 1000, the second 1001, and Wednesday starts at
1000 again.

**Derived, never stored.** A reference is the job's position among that
date's bookings in the order they were made, so it needs no column, no
migration and no allocation step. Two consequences worth knowing, both of
which fall out of that choice rather than being designed around it:

* **Two callers can never be handed the same number.** An allocated
  counter can double-issue under a race; a position in an ordering cannot,
  because two rows cannot occupy one index.
* **Cancelled bookings keep their place.** The ordering counts every job
  for the date whatever its status, so cancelling 1001 does not slide 1002
  down onto a number its caller was never told. Renumbering live
  references would be worse than a gap.

It also means a reference belongs to a *date*: reschedule a booking to
another day and it takes that day's next number, because it is now a
different day's first, second or third booking. The caller is told the new
one.

Only bookings this bot made are counted — anything entered straight into
the calendar by hand is invisible here, so the numbers describe the bot's
own diary rather than the business's whole day.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.db.models import Job
from app.tenancy.models import TenantConfig

#: Four digits, so 1000 is the first and 9999 the last a single date can
#: hold. A business taking nine thousand bookings in one day has outgrown a
#: four-digit reference, and should say so rather than wrap silently.
FIRST_REFERENCE = 1000
LAST_REFERENCE = 9999


def _day_bounds(moment: datetime, tenant: TenantConfig) -> tuple[datetime, datetime]:
    local = moment.astimezone(tenant.tz)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def _ordered(jobs: list[Job]) -> list[Job]:
    """Booking order, with a deterministic tie-break.

    `created_at` alone is not quite enough: two bookings written in the same
    millisecond would otherwise order arbitrarily, and a reference that
    changes between two reads is worse than no reference at all.
    """
    return sorted(jobs, key=lambda job: (job.created_at, job.id))


def reference_from(job: Job, same_day: list[Job]) -> str | None:
    """`job`'s reference, given every job sharing its date. `None` when the
    date has overflowed four digits — the caller is told plainly rather than
    handed a number that belongs to someone else."""
    for index, candidate in enumerate(_ordered(same_day)):
        if candidate.id == job.id:
            number = FIRST_REFERENCE + index
            return str(number) if number <= LAST_REFERENCE else None
    return None


async def reference_for(store, tenant: TenantConfig, job: Job) -> str | None:
    """Look up the date's bookings and work out `job`'s place in them."""
    start, end = _day_bounds(job.scheduled_start, tenant)
    same_day = await store.alist_jobs(tenant.tenant_id, since=start, until=end)
    return reference_from(job, same_day)


async def find_by_reference(
    store,
    tenant: TenantConfig,
    reference: str,
    *,
    on_date: datetime | None = None,
    horizon_days: int = 30,
) -> list[Job]:
    """Every job matching `reference`, soonest first.

    More than one can match: the same four digits are reused every date, by
    design. The caller resolves that by naming a day — which is what a real
    receptionist asks for anyway ("and that was for which day?") — so this
    returns the candidates rather than guessing between them.
    """
    wanted = "".join(ch for ch in reference if ch.isdigit())
    if not wanted:
        return []

    now = datetime.now(tenant.tz)
    if on_date is not None:
        days = [on_date.astimezone(tenant.tz)]
    else:
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        days = [today + timedelta(days=offset) for offset in range(horizon_days + 1)]

    matches: list[Job] = []
    for day in days:
        start, end = _day_bounds(day, tenant)
        same_day = await store.alist_jobs(tenant.tenant_id, since=start, until=end)
        for index, job in enumerate(_ordered(same_day)):
            if str(FIRST_REFERENCE + index) == wanted:
                matches.append(job)
    matches.sort(key=lambda job: job.scheduled_start)
    return matches
