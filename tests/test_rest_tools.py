"""REST API tools (Phase 9.6, app/external/rest.py).

An operator-typed URL is attacker input and an API response is untrusted, so
most of these are about what the tool must refuse or hide: private addresses,
redirects, credentials in logs, oversized or hostile responses, a looping
model. The rest prove the request is built correctly and that a real graph
turn can bind and execute one end to end.
"""

from __future__ import annotations

import ipaddress
import json
import logging

import httpx
import pytest

import app.external.rest as rest
from app.brain.runner import stream_turn
from app.external import external_tools_for
from app.tenancy.models import RestToolConfig
from tests.conftest import ai, mock_http, tool_config

SECRET = "sk_live_super_secret_value"


def _tool(**overrides) -> dict:
    base = {
        "name": "order_status",
        "description": "Look up an order by its number.",
        "url": "https://api.example.com/orders/{order_id}",
        "headers": {"Authorization": "Bearer ${secret}"},
        "auth_secret_ref": "SHOP_API_KEY",
        "params": [
            {"name": "order_id", "location": "path", "description": "Order number"},
            {"name": "verbose", "type": "boolean", "location": "query", "required": False},
        ],
    }
    return {**base, **overrides}


@pytest.fixture
def with_tool(hotel, override_tenant, monkeypatch):
    """Register a tenant carrying REST tools, a resolvable secret, and a
    public address for every host (DNS is never touched in tests)."""

    def _install(*tools: dict):
        tenant = hotel.model_copy(
            update={"rest_tools": [RestToolConfig.model_validate(t) for t in tools]}
        )
        override_tenant(tenant)
        return tenant

    async def _secret(tenant_id, key, env_value, *, client=None):
        return SECRET if key == "SHOP_API_KEY" else None

    async def _public(host):
        return False

    monkeypatch.setattr(rest, "resolve_secret", _secret)
    monkeypatch.setattr(rest, "_is_private_host", _public)
    rest.reset_rest_state()
    yield _install
    rest.set_rest_client(None)
    rest.reset_rest_state()


def _client(handler):
    client, captured = mock_http(handler)
    rest.set_rest_client(client)
    return captured


async def _call(tenant, name="api_order_status", **args) -> str:
    config = {"configurable": {**tool_config(tenant.tenant_id)["configurable"], "thread_id": "t1"}}
    return await rest.call_rest_tool(name, args, config)


class TestRequest:
    async def test_path_query_and_secret_header_are_built(self, with_tool):
        tenant = with_tool(_tool())
        captured = _client(lambda r: httpx.Response(200, json={"status": "shipped"}))

        result = await _call(tenant, order_id="A/1?x=2", verbose=True)

        request = captured[0]
        # The path value is encoded: it can't add segments or a query string.
        assert request.url.raw_path.startswith(b"/orders/A%2F1%3Fx%3D2?")
        assert dict(request.url.params) == {"verbose": "true"}  # no injected "x"
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        assert '"status": "shipped"' in result
        assert "<untrusted-api-response>" in result

    async def test_body_params_are_sent_as_json(self, with_tool):
        tenant = with_tool(
            _tool(
                name="create_ticket",
                method="POST",
                url="https://api.example.com/tickets",
                params=[{"name": "subject", "location": "body"}],
            )
        )
        captured = _client(lambda r: httpx.Response(201, json={"id": 7}))

        await _call(tenant, "api_create_ticket", subject="AC broken")

        assert json.loads(captured[0].content) == {"subject": "AC broken"}

    async def test_a_secret_in_the_url_is_never_logged(self, with_tool, caplog):
        tenant = with_tool(
            _tool(url="https://api.example.com/orders/{order_id}?key=${secret}", headers={})
        )
        _client(lambda r: httpx.Response(200, json={}))

        with caplog.at_level(logging.DEBUG):
            await _call(tenant, order_id="1")

        assert SECRET not in caplog.text


class TestRefusals:
    async def test_a_private_address_is_refused_before_any_request(self, with_tool, monkeypatch):
        tenant = with_tool(_tool())

        async def _private(host):
            return True

        monkeypatch.setattr(rest, "_is_private_host", _private)
        captured = _client(lambda r: httpx.Response(200))

        result = await _call(tenant, order_id="1")

        assert result.startswith("ERROR:") and "private" in result
        assert captured == []

    @pytest.mark.parametrize(
        "ip,private",
        [
            ("127.0.0.1", True),
            ("10.1.2.3", True),
            ("169.254.169.254", True),
            ("192.168.0.1", True),
            ("::1", True),
            ("0.0.0.0", True),
            ("8.8.8.8", False),
        ],
    )
    def test_the_address_classifier(self, ip, private):
        assert rest._is_private_ip(ipaddress.ip_address(ip)) is private

    async def test_a_literal_private_ip_url_is_refused_without_dns(self, hotel, override_tenant):
        override_tenant(
            hotel.model_copy(
                update={
                    "rest_tools": [
                        RestToolConfig.model_validate(
                            _tool(
                                url="https://169.254.169.254/latest/{order_id}",
                                headers={},
                                auth_secret_ref=None,
                            )
                        )
                    ]
                }
            )
        )
        captured = _client(lambda r: httpx.Response(200))
        try:
            result = await _call(hotel, order_id="meta-data")
        finally:
            rest.set_rest_client(None)

        assert "private" in result
        assert captured == []

    async def test_a_redirect_is_reported_not_followed(self, with_tool):
        tenant = with_tool(_tool())
        captured = _client(
            lambda r: httpx.Response(302, headers={"Location": "https://169.254.169.254/"})
        )

        result = await _call(tenant, order_id="1")

        assert result.startswith("ERROR:") and "redirect" in result
        assert len(captured) == 1

    async def test_an_error_status_is_marked_as_failure(self, with_tool):
        tenant = with_tool(_tool())
        _client(lambda r: httpx.Response(404, json={"error": "no such order"}))

        result = await _call(tenant, order_id="1")

        assert result.startswith("ERROR:") and "404" in result

    async def test_a_missing_secret_sends_nothing(self, with_tool, monkeypatch):
        tenant = with_tool(_tool())

        async def _none(*args, **kwargs):
            return None

        monkeypatch.setattr(rest, "resolve_secret", _none)
        captured = _client(lambda r: httpx.Response(200))

        result = await _call(tenant, order_id="1")

        assert result.startswith("ERROR:") and "key is missing" in result
        assert captured == []

    async def test_an_oversized_response_is_truncated(self, with_tool):
        tenant = with_tool(_tool())
        _client(lambda r: httpx.Response(200, text="x" * 50_000))

        result = await _call(tenant, order_id="1")

        assert "[truncated]" in result
        assert len(result) < 5_000

    async def test_a_looping_model_is_cut_off(self, with_tool):
        tenant = with_tool(_tool())
        _client(lambda r: httpx.Response(200, json={}))

        results = [await _call(tenant, order_id=str(i)) for i in range(7)]

        assert not any(r.startswith("ERROR:") for r in results[:5])
        assert all("too many times" in r for r in results[5:])

    async def test_a_tool_not_in_this_tenants_config_does_nothing(self, with_tool):
        tenant = with_tool(_tool())
        captured = _client(lambda r: httpx.Response(200))

        result = await _call(tenant, "api_someone_elses_tool", order_id="1")

        assert result.startswith("ERROR:")
        assert captured == []


class TestConfig:
    @pytest.mark.parametrize(
        "bad",
        [
            {"name": "Has Space"},
            {"url": "http://api.example.com/x"},
            {"params": [{"name": "id", "location": "path"}], "url": "https://a.example/x"},
            {"auth_secret_ref": None},
            {
                "method": "GET",
                "params": [{"name": "x", "location": "body"}],
                "url": "https://a.example/x",
                "headers": {},
                "auth_secret_ref": None,
            },
        ],
    )
    def test_invalid_definitions_fail_at_load(self, bad):
        with pytest.raises(ValueError):
            RestToolConfig.model_validate(_tool(**bad))

    def test_a_write_method_warns_the_model(self, with_tool):
        tool = rest.load_rest_tools(
            with_tool(_tool(method="POST", params=[], url="https://a.example/x"))
        )[0]
        assert "can change data" in tool.description

    async def test_a_disabled_tool_is_not_offered(self, with_tool):
        tenant = with_tool(_tool(enabled=False))
        assert rest.load_rest_tools(tenant) == []

    async def test_a_name_clash_with_a_native_tool_is_dropped(self, with_tool):
        tenant = with_tool(_tool())
        tools = await external_tools_for(tenant, taken={"api_order_status"})
        assert "api_order_status" not in {t.name for t in tools}


async def test_a_real_graph_turn_binds_and_executes_a_rest_tool(with_tool, scripted):
    """The Phase 6 lesson applied to REST: `reason` binds and the `tools` node
    executes through the same `external_tools_for`, so a call the model makes
    actually runs."""
    tenant = with_tool(_tool())
    captured = _client(lambda r: httpx.Response(200, json={"status": "shipped"}))
    scripted(
        ai("Let me check. ", [{"name": "api_order_status", "args": {"order_id": "1042"}}]),
        ai("Your order has shipped."),
    )

    events = [
        e
        async for e in stream_turn(tenant_id=tenant.tenant_id, session_id="r1", text="Order 1042?")
    ]

    assert captured and captured[0].url.path == "/orders/1042"
    result = next(e for e in events if e.type == "tool_result" and e.tool == "api_order_status")
    assert "shipped" in result.text
    assert "Your order has shipped." in "".join(e.text for e in events if e.type == "token")
