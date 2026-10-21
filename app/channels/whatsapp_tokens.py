"""Which credential a bot's WhatsApp sends go out with (Phase 9.5, D5).

The rule this module exists to hold:

| `whatsapp.hosting`  | token                                                   |
|---------------------|---------------------------------------------------------|
| `"platform"` (A)    | the bot's own Vault `whatsapp_access_token`, else the   |
|                     | shared `WHATSAPP_SYSTEM_USER_TOKEN`                     |
| `"client"`   (B)    | the bot's own Vault `whatsapp_access_token` ONLY        |

Option B has no shared fallback, ever — the same rule
`app/mcp/oauth.py` applies to Cal.com grants, for the same reason. A
client-hosted bot whose token is missing must fail loudly: falling back to
OUR system-user token would either be refused by Meta (confusing) or, if our
portfolio can reach that number, send as the wrong business. And a Vault
*error* is never read as "absent" (`resolve_secret`'s contract) — that would
reintroduce the fallback through the back door on a timeout.
"""

from __future__ import annotations

from app.config import get_settings
from app.tenancy.models import TenantConfig
from app.tenancy.secrets import get_tenant_secret, resolve_secret

#: Vault key name, per bot. Lowercase like `calcom_api_key`.
ACCESS_TOKEN_KEY = "whatsapp_access_token"


class WhatsAppNotConnectedError(RuntimeError):
    """No credential exists for this bot's WhatsApp number. Names the fix."""


async def token_for(tenant: TenantConfig) -> str:
    """The bearer token for `tenant`'s Graph API calls.

    Raises `WhatsAppNotConnectedError` when none is configured, and lets
    `TenantSecretError` (a Vault outage) propagate untouched.
    """
    if tenant.whatsapp.hosting == "client":
        token = await get_tenant_secret(tenant.tenant_id, ACCESS_TOKEN_KEY)
        if not token:
            raise WhatsAppNotConnectedError(
                f"bot {tenant.tenant_id!r} is hosted in the client's own WhatsApp account "
                f"but has no Vault {ACCESS_TOKEN_KEY!r} — the client must complete Embedded "
                "Signup again. The shared system-user token is never used for a "
                "client-hosted bot."
            )
        return token

    token = await resolve_secret(
        tenant.tenant_id, ACCESS_TOKEN_KEY, get_settings().whatsapp_system_user_token
    )
    if not token:
        raise WhatsAppNotConnectedError(
            f"bot {tenant.tenant_id!r} is on a platform number but neither its own Vault "
            f"{ACCESS_TOKEN_KEY!r} nor WHATSAPP_SYSTEM_USER_TOKEN is set"
        )
    return token
