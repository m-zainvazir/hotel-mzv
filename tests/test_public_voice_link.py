"""`GET /bot/{widget_key}/voice` — the public "Share agent — live voice" link.

The voice twin of `/bot/{key}`: a permanent URL, addressed by the public
widget key, always serving LIVE config. Two properties carry the weight:
it is OFF unless a bot opts in (widget keys are public and voice minutes are
billed), and the credential inside the page is minted fresh and short-lived,
so the URL can be permanent without the token being.
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.channels.admin import _voice_share
from app.channels.test_links import verify_test_token
from app.channels.voice_page import render_public_voice_page, render_voice_tester_page
from app.main import app
from app.tenancy.models import VoiceChannelToggle


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def _with_voice(tenant, **toggle):
    return tenant.model_copy(
        update={
            "channels": tenant.channels.model_copy(update={"voice": VoiceChannelToggle(**toggle)})
        }
    )


def _config_of(page: str) -> dict:
    return json.loads(re.search(r"const CONFIG = (\{.*?\});", page).group(1))


class TestRoute:
    def test_off_by_default(self, client, hotel):
        assert hotel.channels.voice.public_link is False
        assert client.get(f"/bot/{hotel.widget_keys[0]}/voice").status_code == 404

    def test_serves_a_fresh_live_voice_token_when_switched_on(self, client, hotel, override_tenant):
        override_tenant(_with_voice(hotel, public_link=True))
        response = client.get(f"/bot/{hotel.widget_keys[0]}/voice")

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        config = _config_of(response.text)
        claims = verify_test_token(config["token"])
        assert claims is not None
        assert (claims.tenant_id, claims.mode, claims.variant) == (hotel.tenant_id, "voice", "live")
        assert config["public"] is True
        assert config["greeting"] == hotel.greeting

    def test_voice_turned_off_wins_over_the_public_switch(self, client, hotel, override_tenant):
        override_tenant(_with_voice(hotel, enabled=False, public_link=True))
        assert client.get(f"/bot/{hotel.widget_keys[0]}/voice").status_code == 404

    def test_an_unknown_widget_key_is_404(self, client):
        assert client.get("/bot/pk_widget_not_a_real_key/voice").status_code == 404

    def test_the_relay_switched_off_is_404(self, client, hotel, override_tenant, monkeypatch):
        from app.config import reset_settings_cache

        override_tenant(_with_voice(hotel, public_link=True))
        monkeypatch.setenv("VOICE_LIVE_ENABLED", "false")
        reset_settings_cache()
        assert client.get(f"/bot/{hotel.widget_keys[0]}/voice").status_code == 404


class TestAdminShareField:
    def test_off_explains_how_to_turn_it_on(self, hotel):
        url, note = _voice_share(hotel)
        assert url is None
        assert "Public voice link" in note

    def test_on_is_the_chat_link_plus_voice(self, hotel):
        url, note = _voice_share(_with_voice(hotel, public_link=True))
        assert note is None
        assert url.endswith(f"/bot/{hotel.widget_keys[0]}/voice")


class TestPages:
    def test_the_public_page_hides_operator_detail(self):
        page = render_public_voice_page("Harbor View", "tok", greeting="Hello!")
        assert '<body class="public idle">' in page
        assert "Draft preview" not in page

    def test_the_tester_keeps_its_draft_banner(self):
        page = render_voice_tester_page("Harbor View", "tok", variant="draft")
        assert "Voice draft preview" in page
        assert "public" not in page.split("<body", 1)[1].split(">", 1)[0]

    def test_a_hostile_greeting_cannot_close_the_script_tag(self):
        page = render_public_voice_page("X", "tok", greeting="</script><script>alert(1)")
        assert "</script><script>alert(1)" not in page

    def test_a_non_hex_accent_is_never_written_into_css(self):
        page = render_public_voice_page("X", "tok", greeting="", accent="red;}body{display:none")
        assert "display:none" not in page
