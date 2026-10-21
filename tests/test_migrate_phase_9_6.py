"""scripts/migrate_phase_9_6.py — the per-bot transform (no I/O)."""

from __future__ import annotations

from scripts.migrate_phase_9_6 import migrate


def test_a_stub_bot_loses_hours_and_its_simulated_calendar(northside):
    assert northside.booking.provider == "stub" and northside.hours
    new, changes, _ = migrate(northside)
    assert new.hours == {}
    assert new.booking.provider == "none"
    assert len(changes) == 2


def test_a_persona_used_by_the_bots_own_prompt_is_written_into_it(northside):
    tenant = northside.model_copy(
        update={"persona": "Calm and kind.", "system_prompt_override": "You are X. ${persona}"}
    )
    new, _, _ = migrate(tenant)
    assert new.persona == ""
    assert new.system_prompt_override == "You are X. Calm and kind."


def test_a_persona_on_the_shared_template_is_kept_and_reported(northside):
    tenant = northside.model_copy(update={"persona": "Calm.", "system_prompt_override": None})
    new, _, notes = migrate(tenant)
    assert new.persona == "Calm."
    assert notes


def test_an_already_plain_bot_is_unchanged(northside):
    plain = northside.model_copy(
        update={
            "hours": {},
            "persona": "",
            "booking": northside.booking.model_copy(update={"provider": "none"}),
        }
    )
    _, changes, _ = migrate(plain)
    assert changes == []
