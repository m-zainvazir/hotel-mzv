"""`handoff_guard`: a flagged staff handoff always reaches staff.

Measured live, a model told to escalate a billing dispute still skipped the
call about 1 turn in 6 — once while saying "I've notified our front desk
team". The guard makes that sentence true by escalating for the model.
"""

from __future__ import annotations

from app.brain.runner import stream_turn
from app.db.memory_store import get_store
from tests.conftest import ai


def _with_handoff(tenant):
    return tenant.model_copy(
        update={
            "emergency": tenant.emergency.model_copy(update={"handoff_keywords": ["charged twice"]})
        }
    )


async def _turn(tenant, text, session="hg-1"):
    return [e async for e in stream_turn(tenant_id=tenant.tenant_id, session_id=session, text=text)]


def _escalations(tenant):
    return get_store()._escalations[tenant.tenant_id]


async def test_a_skipped_escalation_is_made_for_the_model(hotel, scripted, override_tenant):
    tenant = _with_handoff(hotel)
    override_tenant(tenant)
    scripted(ai("I'll pass this on to our front desk team."))  # says it, calls nothing

    events = await _turn(tenant, "I was charged twice for the minibar.")

    assert len(_escalations(tenant)) == 1
    assert "Non-urgent" in _escalations(tenant)[0].reason
    types = [e.type for e in events]
    assert "handoff" in types
    assert any(e.type == "tool_start" and e.tool == "escalate" for e in events)


async def test_a_model_that_escalates_is_not_escalated_twice(hotel, scripted, override_tenant):
    tenant = _with_handoff(hotel)
    override_tenant(tenant)
    scripted(
        ai("", [{"name": "escalate", "args": {"reason": "Non-urgent: billing"}}]),
        ai("The front desk team has been notified."),
    )

    await _turn(tenant, "I was charged twice for the minibar.")

    assert len(_escalations(tenant)) == 1


async def test_an_unflagged_turn_never_escalates(hotel, scripted, override_tenant):
    tenant = _with_handoff(hotel)
    override_tenant(tenant)
    scripted(ai("Checkout is at eleven."))

    await _turn(tenant, "What time is checkout?")

    assert _escalations(tenant) == []
