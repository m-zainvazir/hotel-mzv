"""Phase 9.6: the Connections list and write-only secrets routes.

The property that matters most is a negative one: **no route ever returns a
secret value.** Everything else — status per connection, name validation,
operator-only writes — is in service of a panel that can set credentials
without ever displaying one.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.channels.admin as admin_module
import app.tenancy.connections as connections_module
from app.config import reset_settings_cache
from app.main import app
from app.tenancy.models import McpServerConfig, RestToolConfig

_TOKEN = "s3cret-admin-token-that-is-long-enough-to-pass-preflight"
SECRET = "xoxb-this-must-never-come-back"


def _bearer() -> dict:
    return {"Authorization": f"Bearer {_TOKEN}"}


@pytest.fixture
def vault(monkeypatch):
    """An in-memory Vault behind both the read side (connections) and the
    write side (the secrets routes)."""
    store: dict[tuple[str, str], str] = {}

    async def _get(tenant_id, key_name, *, client=None):
        return store.get((tenant_id, key_name))

    async def _set(tenant_id, key_name, value, *, client=None):
        store[(tenant_id, key_name)] = value

    monkeypatch.setattr(connections_module, "get_tenant_secret", _get)
    monkeypatch.setattr(admin_module, "set_tenant_secret", _set)
    return store


@pytest.fixture
def client(monkeypatch, vault):
    monkeypatch.setenv("ADMIN_ENABLED", "true")
    monkeypatch.setenv("ADMIN_AUTH_TOKEN", _TOKEN)
    reset_settings_cache()

    async def _no_draft(tenant_id, *, client=None):
        return None, None

    monkeypatch.setattr(admin_module.tenancy_admin, "get_draft", _no_draft)
    with TestClient(app) as test_client:
        yield test_client
    reset_settings_cache()


def _with(monkeypatch, **update):
    from app.tenancy import loader

    original = loader.get_tenant_config

    def _patched(tenant_id: str):
        return original(tenant_id).model_copy(update=update)

    monkeypatch.setattr(admin_module, "get_tenant_config", _patched)


def _by_id(response) -> dict:
    return {c["id"]: c for c in response.json()["connections"]}


class TestConnections:
    def test_no_calendar_is_reported_as_not_connected(self, client, hotel, monkeypatch):
        _with(monkeypatch, booking=hotel.booking.model_copy(update={"provider": "none"}))
        calendar = _by_id(
            client.get(f"/admin/api/tenants/{hotel.tenant_id}/connections", headers=_bearer())
        )["calendar"]
        assert calendar["status"] == "not_connected"
        assert "staff" in calendar["detail"]

    def test_an_alert_channel_without_its_secret_needs_attention(
        self, client, hotel, monkeypatch, vault
    ):
        _with(
            monkeypatch,
            booking=hotel.booking.model_copy(update={"provider": "none"}),
            emergency=hotel.emergency.model_copy(update={"alert_channels": ["slack", "ntfy"]}),
        )
        vault[(hotel.tenant_id, "NTFY_TOPIC")] = "topic"

        found = _by_id(
            client.get(f"/admin/api/tenants/{hotel.tenant_id}/connections", headers=_bearer())
        )
        assert found["alert:slack"]["status"] == "needs_attention"
        assert found["alert:ntfy"]["status"] == "connected"

    def test_mcp_and_rest_entries_report_presence_never_values(
        self, client, hotel, monkeypatch, vault
    ):
        _with(
            monkeypatch,
            booking=hotel.booking.model_copy(update={"provider": "none"}),
            mcp_servers=[
                McpServerConfig(
                    name="crm",
                    url="https://crm.example.com/mcp?key=${secret}",
                    auth_secret_ref="CRM_KEY",
                )
            ],
            rest_tools=[
                RestToolConfig(
                    name="orders",
                    description="Order lookup",
                    url="https://api.example.com/orders?token=${secret}",
                    auth_secret_ref="SHOP_KEY",
                )
            ],
        )
        vault[(hotel.tenant_id, "CRM_KEY")] = SECRET
        vault[(hotel.tenant_id, "SHOP_KEY")] = SECRET

        response = client.get(
            f"/admin/api/tenants/{hotel.tenant_id}/connections", headers=_bearer()
        )

        assert SECRET not in response.text
        found = _by_id(response)
        assert found["mcp:crm"]["secrets"] == [{"name": "CRM_KEY", "present": True}]
        # Host only — the query string (where a key often lives) never shows.
        assert found["mcp:crm"]["via"] == "MCP · https://crm.example.com"
        assert found["rest:orders"]["status"] == "connected"
        assert "token" not in found["rest:orders"]["via"]


class TestSecrets:
    def test_a_secret_is_stored_and_never_echoed(self, client, hotel, vault):
        response = client.put(
            f"/admin/api/tenants/{hotel.tenant_id}/secrets/SLACK_WEBHOOK_URL",
            json={"value": SECRET},
            headers=_bearer(),
        )
        assert response.status_code == 200
        assert response.json() == {"name": "SLACK_WEBHOOK_URL", "present": True}
        assert SECRET not in response.text
        assert vault[(hotel.tenant_id, "SLACK_WEBHOOK_URL")] == SECRET

    def test_delete_blanks_it(self, client, hotel, vault):
        vault[(hotel.tenant_id, "NTFY_TOPIC")] = "x"
        response = client.delete(
            f"/admin/api/tenants/{hotel.tenant_id}/secrets/NTFY_TOPIC", headers=_bearer()
        )
        assert response.json()["present"] is False
        assert vault[(hotel.tenant_id, "NTFY_TOPIC")] == ""

    @pytest.mark.parametrize("name", ["bad name", "9STARTS_WITH_DIGIT", "calcom_mcp_refresh_token"])
    def test_illegal_or_reserved_names_are_refused(self, client, hotel, vault, name):
        response = client.put(
            f"/admin/api/tenants/{hotel.tenant_id}/secrets/{name}",
            json={"value": "v"},
            headers=_bearer(),
        )
        assert response.status_code in (404, 422)
        assert vault == {}

    def test_an_empty_value_is_refused(self, client, hotel, vault):
        response = client.put(
            f"/admin/api/tenants/{hotel.tenant_id}/secrets/SHOP_KEY",
            json={"value": "   "},
            headers=_bearer(),
        )
        assert response.status_code == 422

    def test_an_unknown_bot_is_404(self, client, vault):
        response = client.put(
            "/admin/api/tenants/no-such-bot/secrets/SHOP_KEY",
            json={"value": "v"},
            headers=_bearer(),
        )
        assert response.status_code == 404
        assert vault == {}

    def test_it_needs_the_admin_token(self, client, hotel, vault):
        response = client.put(
            f"/admin/api/tenants/{hotel.tenant_id}/secrets/SHOP_KEY", json={"value": "v"}
        )
        assert response.status_code == 401
        assert vault == {}

    def test_no_route_reads_a_secret_back(self):
        """Structural: the only secret routes are PUT and DELETE."""
        methods = {
            method
            for route in admin_module.router.routes
            if "/secrets" in getattr(route, "path", "")
            for method in getattr(route, "methods", set())
        }
        assert methods == {"PUT", "DELETE"}
