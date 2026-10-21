"""Last node of every turn: make a flagged staff handoff actually happen.

`emergency_check` flags a message that matched `emergency.handoff_keywords`
("charged twice", "speak to a manager"), and the prompt then tells the model
to call `escalate`. Measured live on harbor-view-suites, the model still
skipped the call about 1 turn in 6 — and in the worst run it *said* "I've
notified our front desk team" with no call at all. A promise to a guest that
nobody keeps is the worst thing a receptionist can do, and no prompt wording
closes that last gap with a small model.

So it becomes a graph guarantee, the same move `_after_tools` made for flow
termination: if this turn was flagged and no `escalate` result exists since
the guest's message, this node calls the tool itself. Whatever the model
said ("the team has been notified") is then true by construction. It never
runs `escalate` twice in a turn, and never runs for an unflagged turn.
"""

from __future__ import annotations

import logging

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from app.brain.state import ReceptionistState

logger = logging.getLogger(__name__)


async def handoff_guard(state: ReceptionistState, config: RunnableConfig) -> dict:
    if not state.get("handoff_requested") or state.get("emergency"):
        # An emergency already makes escalation the model's first instruction,
        # and its own path is what the gas-leak demo relies on — not this.
        return {}

    messages = state.get("messages") or []
    asked = ""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and getattr(message, "name", None) == "escalate":
            return {}  # the model did it; nothing to guarantee
        if isinstance(message, HumanMessage):
            asked = message.content if isinstance(message.content, str) else ""
            break

    # Function-level import: app.tools sits on the import cycle that
    # app/brain/nodes/reason.py documents for its own tools import.
    from app.tools.messaging_tools import escalate

    reason = f"Non-urgent: {state.get('handoff_reason') or 'guest asked for staff'}"
    logger.warning(
        "handoff flagged but the model did not escalate — escalating for it tenant=%s",
        state.get("tenant_id"),
    )
    try:
        text, artifact = await escalate.coroutine(
            reason=reason, caller_summary=asked[:300], config=config
        )
    except Exception:  # noqa: BLE001 — a guard must never break the turn it guards
        logger.exception("forced escalation failed tenant=%s", state.get("tenant_id"))
        return {}
    return {"handoff_forced": {"text": text, "artifact": artifact}}
