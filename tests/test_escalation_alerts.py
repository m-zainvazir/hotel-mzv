"""Escalation alert fan-out (app/tools/messaging/alerts.py): SMS, Slack, ntfy.

The load-bearing properties: every configured channel fires, one failing
channel never stops another, and nothing here can make `escalate` itself fail.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import reset_settings_cache
from app.tools.messaging.alerts import send_escalation_alerts, set_alert_client
from app.tools.messaging_tools import escalate
from tests.conftest import mock_http, tool_config

SLACK_URL = "https://hooks.slack.com/services/T000/B000/secret"


@pytest.fixture
def alert_env(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    monkeypatch.setenv("NTFY_TOPIC", "hv-demo-topic")
    reset_settings_cache()
    yield
    set_alert_client(None)


def _with_channels(hotel, channels):
    return hotel.model_copy(
        update={"emergency": hotel.emergency.model_copy(update={"alert_channels": channels})}
    )


def test_the_default_is_sms_only(hotel):
    assert hotel.emergency.alert_channels == ["sms"]


async def test_slack_and_ntfy_both_fire_with_the_alert_body(hotel, alert_env):
    client, captured = mock_http(lambda request: httpx.Response(200, text="ok"))
    set_alert_client(client)

    result = await send_escalation_alerts(
        _with_channels(hotel, ["slack", "ntfy"]), body="gas smell in room 204"
    )

    assert result == {"slack": True, "ntfy": True}
    by_host = {request.url.host: request for request in captured}
    slack = by_host["hooks.slack.com"]
    assert str(slack.url) == SLACK_URL
    assert "gas smell in room 204" in json.loads(slack.content)["text"]
    ntfy = by_host["ntfy.sh"]
    assert ntfy.url.path == "/hv-demo-topic"
    assert ntfy.content == b"gas smell in room 204"
    assert ntfy.headers["Priority"] == "urgent"


async def test_one_failing_channel_does_not_stop_the_other(hotel, alert_env):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "hooks.slack.com":
            return httpx.Response(500)
        return httpx.Response(200)

    client, captured = mock_http(handler)
    set_alert_client(client)

    result = await send_escalation_alerts(_with_channels(hotel, ["slack", "ntfy"]), body="x")

    assert result == {"slack": False, "ntfy": True}
    assert {request.url.host for request in captured} == {"hooks.slack.com", "ntfy.sh"}


async def test_an_unconfigured_channel_fails_without_any_request(hotel, monkeypatch):
    client, captured = mock_http(lambda request: httpx.Response(200))
    set_alert_client(client)
    try:
        result = await send_escalation_alerts(_with_channels(hotel, ["slack"]), body="x")
    finally:
        set_alert_client(None)

    assert result == {"slack": False}
    assert captured == []


async def test_a_ntfy_title_with_non_latin1_characters_still_sends(hotel, alert_env):
    client, captured = mock_http(lambda request: httpx.Response(200))
    set_alert_client(client)
    tenant = _with_channels(hotel, ["ntfy"]).model_copy(update={"name": "Harbor View – Suites"})

    assert await send_escalation_alerts(tenant, body="x") == {"ntfy": True}
    assert captured[0].headers["Title"] == "Escalation - Harbor View  Suites"


async def test_escalate_still_succeeds_when_every_alert_fails(hotel, alert_env, override_tenant):
    client, _ = mock_http(lambda request: httpx.Response(503))
    set_alert_client(client)
    override_tenant(_with_channels(hotel, ["slack", "ntfy"]))

    result = await escalate.ainvoke(
        {"reason": "gas smell"}, config=tool_config(hotel.tenant_id, channel="voice")
    )

    assert result.startswith("ESCALATED id=")
