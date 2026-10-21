"""Phase 9.5 Step 2 — the Graph API client (app/channels/whatsapp_api.py).

The load-bearing property is isolation: every request goes out as ITS bot —
that bot's bearer, that bot's number in the path — even though one pooled
client serves them all.
"""

from __future__ import annotations

import json

import httpx
import pytest

import app.channels.whatsapp_api as api
from app.channels.whatsapp_api import WhatsAppSendError
from app.channels.whatsapp_schema import text_message
from app.channels.whatsapp_tokens import WhatsAppNotConnectedError
from app.tenancy.models import WhatsAppSettings
from tests.conftest import mock_http

NUMBER_A = "106540352242922"
NUMBER_B = "209876543210987"
USER = "16505551234"


@pytest.fixture
def bots(hotel, monkeypatch):
    """Two bots on two numbers, each with its own token."""
    a = hotel.model_copy(
        update={
            "tenant_id": "bot-a",
            "whatsapp": WhatsAppSettings(
                phone_number_id=NUMBER_A, messaging_account_id="102290129340398"
            ),
        }
    )
    b = hotel.model_copy(
        update={"tenant_id": "bot-b", "whatsapp": WhatsAppSettings(phone_number_id=NUMBER_B)}
    )
    tokens = {"bot-a": "token-for-a", "bot-b": "token-for-b"}

    async def _token_for(tenant):
        return tokens[tenant.tenant_id]

    monkeypatch.setattr(api, "token_for", _token_for)
    return a, b


def _sent(message_id: str = "wamid.OUT_1") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "messaging_product": "whatsapp",
            "contacts": [{"input": USER, "wa_id": USER}],
            "messages": [{"id": message_id}],
        },
    )


async def test_send_posts_as_the_bot_and_returns_metas_message_id(bots):
    a, _ = bots
    client, requests = mock_http(lambda _r: _sent())
    message = text_message(USER, "Hello")
    assert await api.send(a, message, client=client) == "wamid.OUT_1"
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == f"https://graph.facebook.com/v26.0/{NUMBER_A}/messages"
    assert request.headers["authorization"] == "Bearer token-for-a"
    assert json.loads(request.content) == message


async def test_two_bots_never_share_a_credential_or_a_number(bots):
    """The isolation proof: interleaved sends, each with its own token and
    its own number in the path."""
    a, b = bots
    client, requests = mock_http(lambda _r: _sent())
    for bot in (a, b, a, b):
        await api.send(bot, text_message(USER, "hi"), client=client)
    seen = [(r.url.path, r.headers["authorization"]) for r in requests]
    assert seen == [
        (f"/v26.0/{NUMBER_A}/messages", "Bearer token-for-a"),
        (f"/v26.0/{NUMBER_B}/messages", "Bearer token-for-b"),
        (f"/v26.0/{NUMBER_A}/messages", "Bearer token-for-a"),
        (f"/v26.0/{NUMBER_B}/messages", "Bearer token-for-b"),
    ]


async def test_the_shared_client_carries_no_credential(bots):
    client = api._client()
    try:
        assert "authorization" not in {k.lower() for k in client.headers}
    finally:
        await client.aclose()


async def test_a_bot_with_no_number_is_refused_before_any_request(hotel, monkeypatch):
    async def _token_for(_tenant):
        return "unused"

    monkeypatch.setattr(api, "token_for", _token_for)
    client, requests = mock_http(lambda _r: _sent())
    with pytest.raises(WhatsAppNotConnectedError):
        await api.send(hotel, text_message(USER, "hi"), client=client)
    assert requests == []


@pytest.mark.parametrize(
    ("code", "category", "retryable"),
    [
        (131047, "window_closed", False),
        (130429, "retry", True),
        (131056, "retry", True),
        (190, "auth", False),
        (131026, "recipient", False),
        (100, "payload", False),
    ],
)
async def test_a_graph_error_carries_its_code_and_category(bots, code, category, retryable):
    a, _ = bots

    def handler(_r):
        return httpx.Response(
            400, json={"error": {"message": "nope", "type": "OAuthException", "code": code}}
        )

    client, _ = mock_http(handler)
    with pytest.raises(WhatsAppSendError) as caught:
        await api.send(a, text_message(USER, "hi"), client=client)
    assert caught.value.code == code
    assert caught.value.category == category
    assert caught.value.retryable is retryable
    assert caught.value.status == 400


async def test_a_bare_5xx_is_retryable_and_a_bare_4xx_is_not(bots):
    a, _ = bots
    for status, retryable in ((503, True), (404, False)):
        client, _ = mock_http(lambda _r, s=status: httpx.Response(s))
        with pytest.raises(WhatsAppSendError) as caught:
            await api.send(a, text_message(USER, "hi"), client=client)
        assert caught.value.retryable is retryable


async def test_a_timeout_is_retryable_and_named(bots):
    a, _ = bots

    def handler(request):
        raise httpx.ReadTimeout("", request=request)

    client, _ = mock_http(handler)
    with pytest.raises(WhatsAppSendError, match="ReadTimeout") as caught:
        await api.send(a, text_message(USER, "hi"), client=client)
    assert caught.value.retryable


async def test_a_send_with_no_message_id_is_an_error_not_a_silent_success(bots):
    a, _ = bots
    client, _ = mock_http(lambda _r: httpx.Response(200, json={"messages": []}))
    with pytest.raises(WhatsAppSendError, match="no message id"):
        await api.send(a, text_message(USER, "hi"), client=client)


async def test_mark_read_typing_sends_the_read_receipt(bots):
    a, _ = bots
    client, requests = mock_http(lambda _r: httpx.Response(200, json={"success": True}))
    await api.mark_read_typing(a, "wamid.IN_1", client=client)
    body = json.loads(requests[0].content)
    assert body == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.IN_1",
        "typing_indicator": {"type": "text"},
    }
    assert requests[0].url.path == f"/v26.0/{NUMBER_A}/messages"


async def test_download_media_via_the_inline_url(bots):
    a, _ = bots
    url = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1"

    def handler(_r):
        return httpx.Response(200, content=b"OggS-audio", headers={"content-type": "audio/ogg"})

    client, requests = mock_http(handler)
    data, mime = await api.download_media(
        a, "1908647269898587", url=url, max_bytes=1024, client=client
    )
    assert (data, mime) == (b"OggS-audio", "audio/ogg")
    assert requests[0].headers["authorization"] == "Bearer token-for-a"


async def test_download_media_looks_the_url_up_when_not_given(bots):
    a, _ = bots

    def handler(request):
        if request.url.host == "graph.facebook.com":
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/x?mid=2",
                    "mime_type": "image/jpeg",
                    "file_size": 3,
                },
            )
        return httpx.Response(200, content=b"jpg")

    client, requests = mock_http(handler)
    assert await api.download_media(a, "1003383421387256", max_bytes=10, client=client) == (
        b"jpg",
        "image/jpeg",
    )
    assert requests[0].url.path == "/v26.0/1003383421387256"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/steal",
        "http://lookaside.fbsbx.com/x",  # not https
        "https://fbsbx.com.evil.io/x",  # suffix trick
        "https://lookaside.fbsbx.com.evil.io/x",
    ],
)
async def test_our_token_is_never_sent_to_a_non_meta_media_host(bots, url):
    a, _ = bots
    client, requests = mock_http(lambda _r: httpx.Response(200, content=b"x"))
    with pytest.raises(WhatsAppSendError, match="non-Meta"):
        await api.download_media(a, "123", url=url, max_bytes=10, client=client)
    assert requests == [], "no request may carry our bearer to that host"


async def test_media_over_the_cap_is_refused_while_streaming(bots):
    a, _ = bots
    client, _ = mock_http(lambda _r: httpx.Response(200, content=b"x" * 100))
    with pytest.raises(WhatsAppSendError, match="exceeded"):
        await api.download_media(
            a, "123", url="https://lookaside.fbsbx.com/x", max_bytes=10, client=client
        )


async def test_media_declared_over_the_cap_is_refused_before_downloading(bots):
    a, _ = bots

    def handler(_r):
        return httpx.Response(
            200, json={"url": "https://lookaside.fbsbx.com/x", "file_size": 999_999}
        )

    client, requests = mock_http(handler)
    with pytest.raises(WhatsAppSendError, match="limit"):
        await api.download_media(a, "123", max_bytes=10, client=client)
    assert len(requests) == 1  # the lookup only, never the download


async def test_number_info_asks_for_the_status_fields(bots):
    a, _ = bots
    client, requests = mock_http(lambda _r: httpx.Response(200, json={"id": NUMBER_A}))
    await api.number_info(a, client=client)
    assert "quality_rating" in requests[0].url.params["fields"]
    assert requests[0].method == "GET"


async def test_subscribed_apps_lists_the_apps_on_the_bots_messaging_account(bots):
    a, b = bots
    rows = {"data": [{"whatsapp_business_api_data": {"id": "2834559546944813"}}]}
    client, requests = mock_http(lambda _r: httpx.Response(200, json=rows))
    assert await api.subscribed_apps(a, client=client) == rows["data"]
    assert requests[0].url.path == "/v26.0/102290129340398/subscribed_apps"
    with pytest.raises(WhatsAppNotConnectedError, match="messaging_account_id"):
        await api.subscribed_apps(b, client=client)
