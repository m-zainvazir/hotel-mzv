"""Phase 9.5 Step 3 — the `/whatsapp/webhook` route, plus the pages and log
filter that ship with it.

The route's contract: refuse anything unsigned, answer Meta 200 for anything
signed, never wait on the brain, never answer one message twice, and never
route a message to a bot that doesn't own its number.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.channels.whatsapp_turns as turns
from app.config import Settings, reset_settings_cache
from app.logging_config import configure_logging, reset_logging_config
from app.main import app
from app.middleware import QuerySecretFilter, redact_query_secrets
from app.preflight import verify_production_settings
from app.tenancy import loader
from app.tenancy.models import WhatsAppSettings
from app.tenancy.repository import TenantNotFoundError

FIXTURES = Path(__file__).parent / "fixtures" / "whatsapp"
PNID = "106540352242922"  # the phone_number_id in every fixture
SECRET = "test-app-secret"
VERIFY = "test-verify-token"


def _body(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def _sign(body: bytes, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={digest}", "Content-Type": "application/json"}


class _DictRepo:
    def __init__(self, *tenants) -> None:
        self._tenants = {t.tenant_id: t for t in tenants}

    def get(self, tenant_id):
        try:
            return self._tenants[tenant_id]
        except KeyError:
            raise TenantNotFoundError(tenant_id) from None

    def list_ids(self):
        return sorted(self._tenants)

    def find_by_phone(self, _):
        return None

    def find_by_widget_key(self, _):
        return None

    def find_by_assistant_id(self, _):
        return None


@pytest.fixture
def wa_env(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ENABLED", "true")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", VERIFY)
    reset_settings_cache()
    yield monkeypatch
    reset_settings_cache()


@pytest.fixture
def client(wa_env):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def accepted(monkeypatch):
    calls: list = []
    monkeypatch.setattr(turns, "accept", lambda route, message: calls.append((route, message)))
    return calls


@pytest.fixture
def bot(hotel):
    """The fixture number belongs to one enabled bot."""

    def _install(**whatsapp):
        settings = {"enabled": True, "phone_number_id": PNID, **whatsapp}
        tenant = hotel.model_copy(
            update={"tenant_id": "harbor-bot", "whatsapp": WhatsAppSettings(**settings)}
        )
        loader.set_repository(_DictRepo(tenant))
        return tenant

    return _install


def _post(client, name: str, *, headers=None, body: bytes | None = None):
    raw = body if body is not None else _body(name)
    return client.post(
        "/whatsapp/webhook", content=raw, headers=_sign(raw) if headers is None else headers
    )


# --- the switch ------------------------------------------------------------------


def test_both_routes_404_while_whatsapp_is_off(monkeypatch):
    monkeypatch.delenv("WHATSAPP_ENABLED", raising=False)
    reset_settings_cache()
    with TestClient(app) as test_client:
        assert test_client.get("/whatsapp/webhook").status_code == 404
        raw = _body("text")
        assert (
            test_client.post("/whatsapp/webhook", content=raw, headers=_sign(raw)).status_code
            == 404
        )


# --- GET: verification -------------------------------------------------------------


def test_verification_echoes_the_challenge_as_plain_text(client):
    response = client.get(
        "/whatsapp/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"},
    )
    assert response.status_code == 200
    assert response.text == "1158201444"  # not a JSON-quoted string
    assert response.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "params",
    [
        {"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"},
        {"hub.mode": "unsubscribe", "hub.verify_token": VERIFY, "hub.challenge": "1"},
        {"hub.mode": "subscribe", "hub.challenge": "1"},
        {},
    ],
)
def test_verification_refuses_anything_else(client, params):
    assert client.get("/whatsapp/webhook", params=params).status_code == 403


def test_verification_with_no_verify_token_configured_refuses_even_an_empty_one(wa_env):
    wa_env.delenv("WHATSAPP_VERIFY_TOKEN")
    reset_settings_cache()
    with TestClient(app) as test_client:
        response = test_client.get(
            "/whatsapp/webhook",
            params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"},
        )
    assert response.status_code == 403


# --- POST: signatures --------------------------------------------------------------


def test_a_signed_message_is_accepted_and_routed_to_its_bot(client, accepted, bot):
    bot()
    assert _post(client, "text").status_code == 200
    ((route, message),) = accepted
    assert route.tenant.tenant_id == "harbor-bot"
    assert route.kind == "live"
    assert message.as_turn_text() == "Does it come in another color?"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Hub-Signature-256": "sha256=" + "0" * 64},
        {"X-Hub-Signature-256": "md5=abc"},
        # Raw non-ASCII bytes, as a forged request would send them: a 401, not a 500.
        {"X-Hub-Signature-256": "sha256=ünïcödé".encode("latin-1")},
    ],
)
def test_unsigned_or_badly_signed_deliveries_are_refused(client, accepted, bot, headers):
    bot()
    assert _post(client, "text", headers=headers).status_code == 401
    assert accepted == []


def test_a_signature_from_another_secret_is_refused(client, accepted, bot):
    bot()
    raw = _body("text")
    assert _post(client, "text", headers=_sign(raw, "someone-elses-secret")).status_code == 401
    assert accepted == []


def test_the_signature_covers_the_raw_bytes_not_the_parsed_json(client, accepted, bot):
    """Signing a re-serialisation (different whitespace) must not verify:
    the route checks exactly the bytes Meta sent."""
    bot()
    raw = _body("text")
    compact = json.dumps(json.loads(raw), separators=(",", ":")).encode()
    assert _post(client, "text", body=compact, headers=_sign(raw)).status_code == 401
    assert accepted == []


def test_with_no_app_secret_every_delivery_is_refused(wa_env, accepted, bot):
    wa_env.delenv("WHATSAPP_APP_SECRET")
    reset_settings_cache()
    bot()
    with TestClient(app) as test_client:
        raw = _body("text")
        response = test_client.post("/whatsapp/webhook", content=raw, headers=_sign(raw))
    assert response.status_code == 503
    assert accepted == []


def test_an_oversized_delivery_is_refused_before_reading(client, accepted):
    response = client.post(
        "/whatsapp/webhook",
        content=b"{}",
        headers={"Content-Length": str(3 * 1024 * 1024 + 1), "X-Hub-Signature-256": "sha256=x"},
    )
    assert response.status_code == 413


def test_a_signed_body_that_isnt_json_still_gets_its_200(client, accepted):
    raw = b"not json"
    assert _post(client, "", body=raw, headers=_sign(raw)).status_code == 200
    assert accepted == []


# --- POST: routing, dedupe, batching ------------------------------------------------


def test_a_duplicate_delivery_is_answered_once(client, accepted, bot):
    """Meta: retries "can result in duplicate webhook notifications"."""
    bot()
    for _ in range(3):
        assert _post(client, "text").status_code == 200
    assert len(accepted) == 1


def test_a_batched_delivery_hands_over_every_message_in_order(client, accepted, bot):
    bot()
    assert _post(client, "batched").status_code == 200
    assert [m.message_id for _, m in accepted] == ["wamid.BATCH_1", "wamid.BATCH_2"]


@pytest.mark.parametrize(
    "setup",
    ["unknown number", "archived", "whatsapp off"],
)
def test_a_number_nobody_answers_gets_200_and_silence(client, accepted, hotel, setup):
    if setup == "unknown number":
        settings = WhatsAppSettings(enabled=True, phone_number_id="999999999999")
        tenant = hotel.model_copy(update={"tenant_id": "other", "whatsapp": settings})
    elif setup == "archived":
        settings = WhatsAppSettings(enabled=True, phone_number_id=PNID)
        tenant = hotel.model_copy(
            update={"tenant_id": "other", "status": "archived", "whatsapp": settings}
        )
    else:
        settings = WhatsAppSettings(phone_number_id=PNID)
        tenant = hotel.model_copy(update={"tenant_id": "other", "whatsapp": settings})
    loader.set_repository(_DictRepo(tenant))
    assert _post(client, "text").status_code == 200
    assert accepted == []


def test_a_refused_number_is_logged_once_not_once_per_message(client, accepted, hotel, caplog):
    loader.set_repository(_DictRepo(hotel))  # nobody owns PNID
    caplog.set_level(logging.WARNING, logger="app.channels.whatsapp")
    _post(client, "batched")
    _post(client, "text")
    lines = [r for r in caplog.records if "are not answered" in r.getMessage()]
    assert len(lines) == 1


def test_a_moved_number_routes_as_moved(client, accepted, hotel):
    settings = WhatsAppSettings(
        enabled=True, phone_number_id="555000111222", previous_phone_number_ids=[PNID]
    )
    loader.set_repository(_DictRepo(hotel.model_copy(update={"whatsapp": settings})))
    _post(client, "text")
    ((route, _),) = accepted
    assert route.kind == "moved"


def test_a_failing_handler_never_costs_meta_its_200(client, bot, monkeypatch):
    bot()

    def _boom(route, message):
        raise RuntimeError("runner exploded")

    monkeypatch.setattr(turns, "accept", _boom)
    assert _post(client, "batched").status_code == 200


def test_a_failed_status_is_logged_with_its_code_and_no_customer_number(client, caplog):
    caplog.set_level(logging.WARNING, logger="app.channels.whatsapp")
    assert _post(client, "status_failed").status_code == 200
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "131047" in text and "window_closed" in text
    assert "16505551234" not in text


def test_statuses_and_account_events_never_reach_the_runner(client, accepted, bot):
    bot()
    for name in ("status_sent", "status_failed", "account_update_partner_removed"):
        assert _post(client, name).status_code == 200
    assert accepted == []


# --- capture (dev only) -------------------------------------------------------------


def test_capture_writes_the_raw_payload_when_configured(wa_env, accepted, bot, tmp_path):
    wa_env.setenv("WHATSAPP_CAPTURE_DIR", str(tmp_path / "caps"))
    reset_settings_cache()
    bot()
    with TestClient(app) as test_client:
        raw = _body("text")
        test_client.post("/whatsapp/webhook", content=raw, headers=_sign(raw))
    (written,) = (tmp_path / "caps").glob("*.json")
    assert json.loads(written.read_text(encoding="utf-8")) == json.loads(raw)


def test_an_empty_capture_setting_means_off_not_the_working_directory(monkeypatch):
    monkeypatch.setenv("WHATSAPP_CAPTURE_DIR", "")
    assert Settings(_env_file=None).whatsapp_capture_dir is None


def test_production_refuses_capture():
    settings = Settings(
        app_env="production",
        api_auth_token="tok",
        vapi_webhook_secret="s",
        widget_session_secret="w",
        public_base_url="https://api.example.com",
        llm_provider="groq",
        groq_api_key="k",
        whatsapp_enabled=True,
        whatsapp_app_secret="a",
        whatsapp_verify_token="v",
        legal_contact_email="privacy@example.com",
        whatsapp_capture_dir=Path("caps"),
    )
    (problem,) = verify_production_settings(settings)
    assert "WHATSAPP_CAPTURE_DIR" in problem


# --- the access-log filter ------------------------------------------------------------


def test_the_verify_token_never_reaches_an_access_log_line():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "1.2.3.4:5",
            "GET",
            f"/whatsapp/webhook?hub.mode=subscribe&hub.verify_token={VERIFY}&hub.challenge=9",
            "1.1",
            200,
        ),
        None,
    )
    QuerySecretFilter().filter(record)
    line = record.getMessage()
    assert VERIFY not in line
    assert "hub.verify_token=<redacted>&hub.challenge=9" in line


def test_configure_logging_installs_the_filter_on_uvicorns_access_logger():
    reset_logging_config()
    configure_logging()
    access = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, QuerySecretFilter) for f in access.filters)
    configure_logging()  # idempotent: no second filter
    reset_logging_config()
    configure_logging()
    assert sum(isinstance(f, QuerySecretFilter) for f in access.filters) == 1


def test_redaction_leaves_other_query_strings_alone():
    assert redact_query_secrets("/chat?x=1&y=2") == "/chat?x=1&y=2"


# --- /privacy and /data-deletion -------------------------------------------------------


@pytest.mark.parametrize("path", ["/privacy", "/data-deletion"])
def test_the_legal_pages_are_public_and_fully_rendered(path):
    with TestClient(app) as test_client:
        response = test_client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "MZV AI Receptionist" in response.text
    assert "${" not in response.text, "an unfilled placeholder would ship to Meta's reviewer"


def test_the_privacy_page_states_the_real_retention_windows():
    with TestClient(app) as test_client:
        text = test_client.get("/privacy").text
    assert "48 hours" in text and "30 days" in text


def test_an_unset_contact_is_visible_not_invented(monkeypatch):
    monkeypatch.delenv("LEGAL_CONTACT_EMAIL", raising=False)
    reset_settings_cache()
    with TestClient(app) as test_client:
        assert "LEGAL_CONTACT_EMAIL" in test_client.get("/privacy").text


def test_a_configured_contact_is_an_escaped_mailto_link(monkeypatch):
    monkeypatch.setenv("LEGAL_CONTACT_EMAIL", 'privacy@example.com"><script>')
    reset_settings_cache()
    with TestClient(app) as test_client:
        text = test_client.get("/data-deletion").text
    assert "<script>" not in text
    assert 'href="mailto:privacy@example.com&quot;&gt;&lt;script&gt;"' in text


def test_production_wants_a_contact_address_once_whatsapp_is_on():
    settings = Settings(
        app_env="production",
        api_auth_token="tok",
        vapi_webhook_secret="s",
        widget_session_secret="w",
        public_base_url="https://api.example.com",
        llm_provider="groq",
        groq_api_key="k",
        whatsapp_enabled=True,
        whatsapp_app_secret="a",
        whatsapp_verify_token="v",
    )
    (problem,) = verify_production_settings(settings)
    assert "LEGAL_CONTACT_EMAIL" in problem
