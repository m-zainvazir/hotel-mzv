"""Phase 9.5 Step 1 — WhatsApp config, routing and credentials.

Nothing here talks to Meta. What it pins down is the part of the WhatsApp
channel that decides *which bot* a number belongs to and *which credential*
that bot sends with — the two places a mistake becomes a cross-tenant leak
(plans/phase9.5-whatsapp-deployment.md, D4 and D5).
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.channels.admin as admin_module
from app.channels.admin_auth import require_admin
from app.channels.whatsapp_tokens import (
    ACCESS_TOKEN_KEY,
    WhatsAppNotConnectedError,
    token_for,
)
from app.config import Settings, get_settings, reset_settings_cache
from app.main import _whatsapp_health, app
from app.preflight import verify_production_settings
from app.tenancy import loader
from app.tenancy import secrets as secrets_module
from app.tenancy.admin import (
    OPERATOR_ONLY_PATHS,
    WhatsAppNumberConflictError,
    operator_only_violations,
    save_draft,
    save_tenant,
    whatsapp_number_owner,
)
from app.tenancy.loader import require_channel_enabled, resolve_whatsapp_number
from app.tenancy.models import TenantConfig, WhatsAppSettings
from app.tenancy.repository import (
    ChannelDisabledError,
    TenantArchivedError,
    TenantNotFoundError,
)
from app.tenancy.secrets import TenantSecretError, clear_secret_cache
from tests.conftest import mock_http

NUMBER_A = "106540352242922"
NUMBER_B = "209876543210987"
OLD_NUMBER = "300000000000001"


def _with_whatsapp(tenant: TenantConfig, **fields) -> TenantConfig:
    return tenant.model_copy(update={"whatsapp": WhatsAppSettings(**fields)})


class _DictRepo:
    """Every bot passed in is visible to `list_ids()` — unlike
    `override_tenant`, whose `list_ids()` is the base JSON repository's, so a
    bot that only exists as an override would be invisible to the scan."""

    def __init__(self, *tenants: TenantConfig) -> None:
        self._tenants = {t.tenant_id: t for t in tenants}

    def get(self, tenant_id: str) -> TenantConfig:
        try:
            return self._tenants[tenant_id]
        except KeyError:
            raise TenantNotFoundError(tenant_id) from None

    def list_ids(self) -> list[str]:
        return sorted(self._tenants)

    def find_by_phone(self, phone_number: str):
        return None

    def find_by_widget_key(self, widget_key: str):
        return None

    def find_by_assistant_id(self, assistant_id: str):
        return None


@pytest.fixture
def bots(hotel):
    """Install a repository of bots built from `hotel`, keyed by tenant_id."""

    def _install(**configs: dict) -> dict[str, TenantConfig]:
        built = {
            tenant_id: hotel.model_copy(
                update={
                    "tenant_id": tenant_id,
                    **{k: v for k, v in fields.items() if k != "whatsapp"},
                    "whatsapp": WhatsAppSettings(**fields.get("whatsapp", {})),
                }
            )
            for tenant_id, fields in configs.items()
        }
        loader.set_repository(_DictRepo(*built.values()))
        return built

    return _install


# --- the model ---------------------------------------------------------------


def test_every_existing_bot_inherits_whatsapp_off_with_no_edit():
    """`whatsapp` rides in the config JSONB; a bot whose JSON never mentions
    it must load, and must not answer on WhatsApp."""
    repository = loader.get_repository()
    ids = repository.list_ids()
    assert ids, "expected committed tenant JSON under content/tenants/"
    for tenant_id in ids:
        settings = repository.get(tenant_id).whatsapp
        assert settings.enabled is False
        assert settings.phone_number_id is None
        assert settings.hosting == "platform"


def test_enabled_needs_a_number():
    with pytest.raises(ValidationError, match="phone_number_id"):
        WhatsAppSettings(enabled=True)


def test_coexistence_is_only_possible_on_a_client_hosted_number():
    with pytest.raises(ValidationError, match="coexistence"):
        WhatsAppSettings(phone_number_id=NUMBER_A, coexistence=True)
    assert WhatsAppSettings(phone_number_id=NUMBER_A, hosting="client", coexistence=True)


@pytest.mark.parametrize("bad", ["+923001234567", "1065-4035", "abc12345", "123"])
def test_ids_must_be_digits(bad):
    with pytest.raises(ValidationError):
        WhatsAppSettings(phone_number_id=bad)


def test_the_live_number_cannot_also_be_a_previous_one():
    with pytest.raises(ValidationError, match="previous"):
        WhatsAppSettings(phone_number_id=NUMBER_A, previous_phone_number_ids=[NUMBER_A])


def test_the_list_button_label_fits_metas_20_character_limit():
    with pytest.raises(ValidationError):
        WhatsAppSettings(list_button_label="x" * 21)


def test_routes_distinguishes_live_moved_and_unrelated():
    settings = WhatsAppSettings(phone_number_id=NUMBER_A, previous_phone_number_ids=[OLD_NUMBER])
    assert settings.routes(NUMBER_A) == "live"
    assert settings.routes(OLD_NUMBER) == "moved"
    assert settings.routes(NUMBER_B) is None


def test_the_section_round_trips_through_the_config_jsonb(hotel):
    """What sync_tenant writes and SupabaseTenantRepository reads back."""
    configured = _with_whatsapp(
        hotel, enabled=True, phone_number_id=NUMBER_A, messaging_account_id="102290129340398"
    )
    restored = TenantConfig.model_validate(json.loads(configured.model_dump_json()))
    assert restored.whatsapp == configured.whatsapp


# --- routing: resolve_whatsapp_number ---------------------------------------


def test_a_live_number_routes_to_its_bot(bots):
    bots(a={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}}, b={})
    route = resolve_whatsapp_number(NUMBER_A)
    assert route.tenant.tenant_id == "a"
    assert route.kind == "live"


def test_two_bots_on_two_numbers_route_independently(bots):
    bots(
        a={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}},
        b={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_B}},
    )
    assert resolve_whatsapp_number(NUMBER_A).tenant.tenant_id == "a"
    assert resolve_whatsapp_number(NUMBER_B).tenant.tenant_id == "b"


def test_an_unknown_number_is_refused(bots):
    bots(a={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}})
    with pytest.raises(TenantNotFoundError):
        resolve_whatsapp_number(NUMBER_B)


def test_two_live_owners_fail_closed(bots, caplog):
    """A number answered by the wrong bot is a cross-tenant leak, so an
    ambiguous number answers for nobody."""
    bots(
        a={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}},
        b={"whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}},
    )
    with pytest.raises(TenantNotFoundError, match="ambiguous"):
        resolve_whatsapp_number(NUMBER_A)
    assert any("more than one bot" in r.getMessage() for r in caplog.records)


def test_a_retired_number_forwards_as_moved(bots):
    bots(
        a={
            "whatsapp": {
                "enabled": True,
                "phone_number_id": NUMBER_B,
                "previous_phone_number_ids": [OLD_NUMBER],
            }
        }
    )
    route = resolve_whatsapp_number(OLD_NUMBER)
    assert route.tenant.tenant_id == "a"
    assert route.kind == "moved"


def test_a_reassigned_retired_number_belongs_to_its_new_live_owner(bots):
    bots(
        a={
            "whatsapp": {
                "enabled": True,
                "phone_number_id": NUMBER_B,
                "previous_phone_number_ids": [OLD_NUMBER],
            }
        },
        b={"whatsapp": {"enabled": True, "phone_number_id": OLD_NUMBER}},
    )
    route = resolve_whatsapp_number(OLD_NUMBER)
    assert (route.tenant.tenant_id, route.kind) == ("b", "live")


def test_two_bots_forwarding_one_retired_number_fail_closed(bots):
    bots(
        a={
            "whatsapp": {
                "enabled": True,
                "phone_number_id": NUMBER_A,
                "previous_phone_number_ids": [OLD_NUMBER],
            }
        },
        b={
            "whatsapp": {
                "enabled": True,
                "phone_number_id": NUMBER_B,
                "previous_phone_number_ids": [OLD_NUMBER],
            }
        },
    )
    with pytest.raises(TenantNotFoundError, match="ambiguous"):
        resolve_whatsapp_number(OLD_NUMBER)


def test_an_archived_bot_is_refused(bots):
    bots(a={"status": "archived", "whatsapp": {"enabled": True, "phone_number_id": NUMBER_A}})
    with pytest.raises(TenantArchivedError):
        resolve_whatsapp_number(NUMBER_A)


def test_a_bot_with_whatsapp_off_is_refused_with_the_specific_error(bots):
    """ChannelDisabledError subclasses TenantNotFoundError (CLAUDE.md), so a
    caller with one `except TenantNotFoundError` covers it — but it must be
    the specific class, so the log line names the real reason."""
    bots(a={"whatsapp": {"phone_number_id": NUMBER_A}})
    with pytest.raises(ChannelDisabledError):
        resolve_whatsapp_number(NUMBER_A)


def test_require_channel_enabled_refuses_an_unknown_channel(hotel):
    """D1: WhatsApp is brain channel "chat" with its own switch. An adapter
    inventing `channel="whatsapp"` used to sail past every kill switch."""
    with pytest.raises(ValueError, match="unknown channel"):
        require_channel_enabled(hotel, "whatsapp")
    require_channel_enabled(hotel, "chat")
    require_channel_enabled(hotel, "voice")


# --- the admin write path ----------------------------------------------------


def test_whatsapp_routing_fields_are_operator_only(hotel):
    for path in (
        "whatsapp.hosting",
        "whatsapp.phone_number_id",
        "whatsapp.messaging_account_id",
        "whatsapp.previous_phone_number_ids",
        "whatsapp.coexistence",
    ):
        assert path in OPERATOR_ONLY_PATHS
    moved = _with_whatsapp(hotel, phone_number_id=NUMBER_A)
    assert "whatsapp.phone_number_id" in operator_only_violations(hotel, moved)
    # Turning it on or tuning a cap is ordinary editing.
    tuned = _with_whatsapp(hotel, max_turns_per_day=50)
    assert operator_only_violations(hotel, tuned) == []


def test_number_owner_names_the_other_bot_and_ignores_retired_numbers(bots):
    built = bots(
        a={"whatsapp": {"phone_number_id": NUMBER_A}},
        b={"whatsapp": {"phone_number_id": NUMBER_B, "previous_phone_number_ids": [OLD_NUMBER]}},
        c={},
    )
    claims_a = built["c"].model_copy(
        update={"whatsapp": WhatsAppSettings(phone_number_id=NUMBER_A)}
    )
    claims_old = built["c"].model_copy(
        update={"whatsapp": WhatsAppSettings(phone_number_id=OLD_NUMBER)}
    )
    assert whatsapp_number_owner(claims_a) == "a"
    assert whatsapp_number_owner(claims_old) is None
    assert whatsapp_number_owner(built["a"]) is None  # its own number


@pytest.fixture
def _supabase_configured(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "test-secret-key")
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.mark.usefixtures("_supabase_configured")
async def test_save_tenant_refuses_a_number_another_bot_holds_and_writes_nothing(bots):
    built = bots(a={"whatsapp": {"phone_number_id": NUMBER_A}}, b={})
    claims = built["b"].model_copy(update={"whatsapp": WhatsAppSettings(phone_number_id=NUMBER_A)})

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"updated_at": "v1", "config": {}}])

    client, requests = mock_http(handler)
    with pytest.raises(WhatsAppNumberConflictError, match="'a'"):
        await save_tenant(claims, expected_version=None, client=client)
    assert all(r.method == "GET" for r in requests), "nothing may be written"


@pytest.mark.usefixtures("_supabase_configured")
async def test_save_draft_refuses_it_too(bots):
    built = bots(a={"whatsapp": {"phone_number_id": NUMBER_A}}, b={})
    claims = built["b"].model_copy(update={"whatsapp": WhatsAppSettings(phone_number_id=NUMBER_A)})
    client, requests = mock_http(lambda _r: httpx.Response(201, json=[]))
    with pytest.raises(WhatsAppNumberConflictError):
        await save_draft(claims, expected_version=None, client=client)
    assert requests == []


_ADMIN_TOKEN = "s3cret-admin-token-that-is-long-enough-to-pass-preflight"


@pytest.fixture
def admin_client(monkeypatch, _supabase_configured):
    monkeypatch.setenv("ADMIN_ENABLED", "true")
    monkeypatch.setenv("ADMIN_AUTH_TOKEN", _ADMIN_TOKEN)
    reset_settings_cache()

    async def _no_draft(tenant_id, *, client=None):
        return None, None

    async def _no_live_version(tenant_id, *, client=None):
        return None

    async def _version(tenant_id, *, client=None):
        return "v1"

    monkeypatch.setattr(admin_module.tenancy_admin, "get_draft", _no_draft)
    monkeypatch.setattr(admin_module.tenancy_admin, "get_live_version", _no_live_version)
    monkeypatch.setattr(admin_module.tenancy_admin, "get_tenant_version", _version)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.pop(require_admin, None)


def test_the_put_route_maps_a_number_conflict_to_409(admin_client, bots):
    """End to end through the real save_draft: the check runs before any
    write, so no Supabase call is ever attempted."""
    bots(**{"hotel-mzv": {}, "other-bot": {"whatsapp": {"phone_number_id": NUMBER_A}}})
    response = admin_client.put(
        "/admin/api/tenants/hotel-mzv",
        json={"whatsapp": {"phone_number_id": NUMBER_A}},
        headers={"Authorization": f"Bearer {_ADMIN_TOKEN}"},
    )
    assert response.status_code == 409
    assert "other-bot" in response.json()["detail"]


def test_a_cloned_bot_is_never_born_on_its_sources_number(admin_client, bots, monkeypatch, hotel):
    bots(
        **{
            "hotel-mzv": {
                # Clone clears booking.event_type_id, so a Cal.com source
                # would fail validation before the WhatsApp reset is reached.
                "booking": hotel.booking.model_copy(update={"provider": "stub"}),
                "whatsapp": {
                    "enabled": True,
                    "phone_number_id": NUMBER_A,
                    "previous_phone_number_ids": [OLD_NUMBER],
                },
            }
        }
    )
    captured: dict = {}

    async def _fake_create(config, *, client=None):
        captured["config"] = config
        return config

    monkeypatch.setattr(admin_module.tenancy_admin, "create_tenant", _fake_create)
    response = admin_client.post(
        "/admin/api/tenants",
        json={
            "mode": "clone",
            "source_tenant_id": "hotel-mzv",
            "tenant_id": "hotel-clone",
            "name": "Hotel Clone",
            "trade": "hotel",
            "greeting": "Hello",
            "escalation_phone": "+923001234567",
        },
        headers={"Authorization": f"Bearer {_ADMIN_TOKEN}"},
    )
    assert response.status_code == 201, response.text
    assert captured["config"].whatsapp == WhatsAppSettings()


# --- credentials: token_for (D5) ---------------------------------------------


@pytest.fixture
def vault(monkeypatch):
    """Stand in for the Vault RPC. Values: a str (found), None (absent), or
    an Exception instance (raised — a Vault outage)."""
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("WHATSAPP_SYSTEM_USER_TOKEN", "shared-system-user-token")
    reset_settings_cache()
    clear_secret_cache()
    values: dict[tuple[str, str], object] = {}

    async def _fake_fetch(tenant_id, key_name, *, client):
        value = values.get((tenant_id, key_name))
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(secrets_module, "_fetch", _fake_fetch)
    yield values
    clear_secret_cache()
    reset_settings_cache()


async def test_a_platform_bot_uses_the_shared_system_user_token(vault, hotel):
    assert await token_for(_with_whatsapp(hotel, phone_number_id=NUMBER_A)) == (
        "shared-system-user-token"
    )


async def test_a_platform_bot_with_its_own_token_uses_that(vault, hotel):
    vault[(hotel.tenant_id, ACCESS_TOKEN_KEY)] = "per-bot-token"
    assert await token_for(_with_whatsapp(hotel, phone_number_id=NUMBER_A)) == "per-bot-token"


async def test_a_client_bot_uses_only_its_own_token(vault, hotel):
    vault[(hotel.tenant_id, ACCESS_TOKEN_KEY)] = "client-business-token"
    tenant = _with_whatsapp(hotel, phone_number_id=NUMBER_A, hosting="client")
    assert await token_for(tenant) == "client-business-token"


async def test_a_client_bot_with_no_token_never_falls_back_to_ours(vault, hotel):
    """The safety property of Option B: the shared token IS set, and must
    still not be used — it would send as the wrong business."""
    assert get_settings().whatsapp_system_user_token == "shared-system-user-token"
    tenant = _with_whatsapp(hotel, phone_number_id=NUMBER_A, hosting="client")
    with pytest.raises(WhatsAppNotConnectedError, match="never used"):
        await token_for(tenant)


@pytest.mark.parametrize("hosting", ["platform", "client"])
async def test_a_vault_outage_is_never_read_as_absent(vault, hotel, hosting):
    vault[(hotel.tenant_id, ACCESS_TOKEN_KEY)] = TenantSecretError("vault timed out")
    tenant = _with_whatsapp(hotel, phone_number_id=NUMBER_A, hosting=hosting)
    with pytest.raises(TenantSecretError):
        await token_for(tenant)


async def test_a_platform_bot_with_no_credential_at_all_names_both_options(
    vault, hotel, monkeypatch
):
    monkeypatch.delenv("WHATSAPP_SYSTEM_USER_TOKEN")
    reset_settings_cache()
    with pytest.raises(WhatsAppNotConnectedError, match="WHATSAPP_SYSTEM_USER_TOKEN"):
        await token_for(_with_whatsapp(hotel, phone_number_id=NUMBER_A))


# --- settings, preflight, /health --------------------------------------------

_PRODUCTION = dict(
    app_env="production",
    api_auth_token="tok",
    vapi_webhook_secret="sh4red",
    widget_session_secret="widgetsecret",
    public_base_url="https://api.example.com",
    llm_provider="groq",
    groq_api_key="gsk_test",
)


def test_whatsapp_off_adds_no_production_problems():
    assert verify_production_settings(Settings(**_PRODUCTION)) == []


def test_whatsapp_on_without_its_secrets_fails_production_closed():
    problems = verify_production_settings(Settings(**_PRODUCTION, whatsapp_enabled=True))
    assert any("WHATSAPP_APP_SECRET" in p for p in problems)
    assert any("WHATSAPP_VERIFY_TOKEN" in p for p in problems)


def test_whatsapp_on_with_its_secrets_is_clean():
    settings = Settings(
        **_PRODUCTION,
        whatsapp_enabled=True,
        whatsapp_app_secret="app-secret",
        whatsapp_verify_token="verify-me",
        legal_contact_email="privacy@example.com",
    )
    assert verify_production_settings(settings) == []


def test_tech_provider_without_an_embedded_signup_config_is_a_problem():
    settings = Settings(
        **_PRODUCTION,
        whatsapp_enabled=True,
        whatsapp_app_secret="app-secret",
        whatsapp_verify_token="verify-me",
        legal_contact_email="privacy@example.com",
        whatsapp_tech_provider=True,
    )
    problems = verify_production_settings(settings)
    assert len(problems) == 1
    assert "EMBEDDED_SIGNUP_CONFIG_ID" in problems[0]


def test_health_reports_whatsapp_status_from_config_alone():
    assert _whatsapp_health(Settings()) == "off"
    assert _whatsapp_health(Settings(whatsapp_enabled=True)) == "misconfigured"
    assert (
        _whatsapp_health(
            Settings(whatsapp_enabled=True, whatsapp_app_secret="s", whatsapp_verify_token="v")
        )
        == "ready"
    )


def test_the_dead_twilio_whatsapp_setting_is_gone():
    """It pointed at a transport this phase rejected and nothing read it."""
    assert "twilio_whatsapp_from" not in Settings.model_fields
