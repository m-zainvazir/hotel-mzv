"""Tier-2 tools from outside the codebase: MCP servers and REST API tools.

`external_tools_for` is the ONE place both `reason` (which binds tools) and
the `tools` node (which executes them) get the non-native set from. Two call
sites building their own lists is the Phase 6 bug — a model emitting a call
the executor had never heard of — so there is deliberately no other way in.
"""

from __future__ import annotations

import logging

from langchain_core.tools import BaseTool

from app.tenancy.models import TenantConfig

logger = logging.getLogger(__name__)


async def external_tools_for(
    tenant: TenantConfig, *, taken: set[str] | None = None
) -> list[BaseTool]:
    """MCP tools then REST tools, with any name already in `taken` (the native
    tools) or seen earlier dropped — a duplicate name 400s the whole request at
    every LLM provider, so one misnamed tool must not take the bot down."""
    # Function-level imports: app.mcp / app.external.rest import app.tools,
    # which sits on the import cycle app/brain/nodes/reason.py documents.
    from app.external.rest import load_rest_tools
    from app.mcp.client import load_mcp_tools

    seen = set(taken or ())
    tools: list[BaseTool] = []
    for tool in [*await load_mcp_tools(tenant), *load_rest_tools(tenant)]:
        if tool.name in seen:
            logger.warning(
                "dropping duplicate tool name %r for tenant=%s", tool.name, tenant.tenant_id
            )
            continue
        seen.add(tool.name)
        tools.append(tool)
    return tools
