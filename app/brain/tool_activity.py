"""What a viewer may see of a tool call: its name, where it ran, how it went.

The brain's own `tool_start` / `tool_result` events carry raw arguments and
raw output — guest names, phone numbers, SQL, Cal.com payloads — and both
channels have always dropped them (app/channels/chat.py, app/voice/session.py).
`ui.show_tool_calls` lets an operator show a *visual* of tool activity instead,
the way Vapi's call log interleaves tool calls with the transcript, and this
module is the one place that decides what that visual may contain:

* the tool's name, and the MCP server (or built-in integration) it went through
* for a SQL tool, only the name of the function called — `lookup_room`, never
  the query or its values
* whether it finished OK, and nothing of what it returned

Presentation tools (`offer_actions`, `offer_cards`, `start_flow`) are hidden:
their result is already on screen as buttons/cards, and a row saying so is
noise. Never spoken on voice — this only ever becomes a display event.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from app.brain.events import BrainEvent
from app.tenancy.models import TenantConfig

_HIDDEN = frozenset({"offer_actions", "offer_cards", "start_flow"})
_BOOKING_TOOLS = frozenset(
    {"check_availability", "book_job", "cancel_booking", "reschedule_booking"}
)
#: `select public.lookup_room('204', 'Brooks')` -> "lookup_room". Only the
#: identifier is ever extracted; the arguments never leave this function.
_SQL_FUNCTION = re.compile(r"\b(?:public\.)?([a-z_][a-z0-9_]*)\s*\(", re.IGNORECASE)
_SQL_KEYWORDS = frozenset({"select", "coalesce", "count", "now", "lower", "upper", "trim"})


def shows_tool_calls(tenant: TenantConfig, channel: Literal["chat", "voice"]) -> bool:
    setting = tenant.ui.show_tool_calls
    return setting == "both" or setting == channel


def tool_activity(
    event: BrainEvent, tenant: TenantConfig, *, started_at: dict[str, list[float]], now: float
) -> dict[str, Any] | None:
    """The display payload for a `tool_start`/`tool_result`, or None to hide it.

    `started_at` is per-turn state owned by the caller: start times queued per
    tool name, so a result can report how long its call took.
    """
    name = event.tool or ""
    if event.type not in ("tool_start", "tool_result") or not name or name in _HIDDEN:
        return None

    via, label = _route(name, tenant)
    if event.type == "tool_start":
        started_at.setdefault(name, []).append(now)
        detail = _sql_function(event.data) if label.endswith("execute_sql") else None
        return {"phase": "start", "name": label, "via": via, "detail": detail}

    queue = started_at.get(name) or []
    began = queue.pop(0) if queue else None
    ok = not (event.text or "").lstrip().upper().startswith("ERROR")
    return {
        "phase": "done",
        "name": label,
        "via": via,
        "ok": ok,
        "ms": round((now - began) * 1000) if began is not None else None,
    }


def _route(name: str, tenant: TenantConfig) -> tuple[str, str]:
    """(where it ran, the tool's own name). MCP tools arrive prefixed
    `<server>_<tool>` (app/mcp/client.py's `tool_name_prefix=True`)."""
    for rest in tenant.rest_tools:
        if name == rest.tool_name:
            return "REST API", rest.name
    for server in tenant.mcp_servers:
        prefix = f"{server.name}_"
        if name.startswith(prefix):
            return f"{server.name} MCP", name.removeprefix(prefix)
    if name in _BOOKING_TOOLS:
        provider = tenant.booking.provider
        if provider == "mcp_calcom":
            return "Cal.com MCP", name
        if provider == "calcom":
            return "Cal.com API", name
    if name == "search_knowledge":
        return "knowledge base", name
    return "built-in", name


def _sql_function(args: dict[str, Any]) -> str | None:
    query = args.get("query") or args.get("sql")
    if not isinstance(query, str):
        return None
    for match in _SQL_FUNCTION.finditer(query):
        if match.group(1).lower() not in _SQL_KEYWORDS:
            return match.group(1)
    return None
