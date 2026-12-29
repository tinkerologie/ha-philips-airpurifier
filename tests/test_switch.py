"""Tests for Philips AirPurifier switch platform."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.philips_airpurifier.const import (
    CONF_DEVICE_ID,
    CONF_MODEL,
    CONF_STATUS,
    CONF_UPDATE_WATCHDOG,
    DOMAIN,
    PhilipsApi,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, CONF_HOST, CONF_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import TEST_DEVICE_ID, TEST_HOST, TEST_MODEL, TEST_NAME

from tests.harness import MockConfigEntry


async def test_switch_setup(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test switch entity is created correctly."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    # AC3858/51 (Gen1) has one switch: child_lock
    assert len(switch_entries) == 1

    # Verify child lock switch
    child_lock = next(e for e in switch_entries if "child_lock" in e.entity_id)
    assert child_lock.unique_id == f"{TEST_MODEL}-{TEST_DEVICE_ID}-cl"
    assert child_lock.translation_key == "child_lock"


async def test_switch_is_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test switch state is off when device reports off value."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)
    entity_id = child_lock_entry.entity_id

    # MOCK_STATUS_GEN1 has "cl": False (child lock off)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


async def test_switch_is_off_when_status_key_missing(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Missing status value reports off, not on."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    child_lock_entry = next(e for e in entries if e.domain == SWITCH_DOMAIN and "child_lock" in e.entity_id)

    coordinator = init_integration.runtime_data
    coordinator.data.pop("cl", None)
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    state = hass.states.get(child_lock_entry.entity_id)
    assert state is not None
    assert state.state == STATE_OFF


async def test_switch_is_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test switch state is on when device reports on value."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)
    entity_id = child_lock_entry.entity_id

    # Update coordinator data to simulate device reporting child lock as on
    coordinator = init_integration.runtime_data
    coordinator.data["cl"] = True
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


async def test_switch_turn_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning on the switch."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)
    entity_id = child_lock_entry.entity_id

    # Ensure switch starts in off state
    coordinator = init_integration.runtime_data
    coordinator.data["cl"] = False
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    # Verify initial state is off
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF

    # Call turn_on service
    await hass.services.async_call(
        SWITCH_DOMAIN,
        "turn_on",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Verify set_control_values was called with correct data
    # For child_lock (cl), on_value is True
    mock_coap_client.set_control_values.assert_called_with(data={"cl": True})

    # Verify state is updated to on
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON


async def test_switch_turn_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning off the switch."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)
    entity_id = child_lock_entry.entity_id

    # First, turn on the switch
    coordinator = init_integration.runtime_data
    coordinator.data["cl"] = True
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    # Verify state is on
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON

    # Call turn_off service
    await hass.services.async_call(
        SWITCH_DOMAIN,
        "turn_off",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Verify set_control_values was called with correct data
    # For child_lock (cl), off_value is False
    mock_coap_client.set_control_values.assert_called_with(data={"cl": False})

    # Verify state is updated to off
    state = hass.states.get(entity_id)
    assert state.state == STATE_OFF


async def test_switch_unique_id_format(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test switch unique_id follows the correct format."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)

    # Verify unique_id follows the pattern model-device_id-kind
    expected_unique_id = f"{TEST_MODEL}-{TEST_DEVICE_ID}-cl"
    assert child_lock_entry.unique_id == expected_unique_id


async def test_switch_entity_id_format(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test switch entity_id follows Home Assistant naming conventions."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)

    # Entity ID should be like: switch.living_room_child_lock
    # (test name is "Living Room" which becomes "living_room")
    assert child_lock_entry.entity_id.startswith("switch.")
    assert "child_lock" in child_lock_entry.entity_id


async def test_switch_entity_category(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test switch has correct entity category."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, init_integration.entry_id)
    switch_entries = [e for e in entries if e.domain == SWITCH_DOMAIN]

    child_lock_entry = next(e for e in switch_entries if "child_lock" in e.entity_id)

    # child_lock should have entity_category CONFIG
    assert child_lock_entry.entity_category == "config"


async def _setup_entry_for_model(
    hass: HomeAssistant,
    model: str,
    status: dict[str, Any],
    *,
    options: dict[str, Any] | None = None,
) -> tuple[MockConfigEntry, AsyncMock]:
    """Set up a full integration entry for a model and return the entry and set_control_values mock."""
    client = MagicMock()
    client.get_status = AsyncMock(return_value=(dict(status), 60))
    client.set_control_values = AsyncMock(return_value=True)
    client.shutdown = AsyncMock()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: model,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: dict(status),
        },
        options=options or {},
        unique_id=f"{model}-{TEST_DEVICE_ID}",
    )
    entry.add_to_hass(hass)

    with (
        patch("custom_components.philips_airpurifier.CoAPClient.create", AsyncMock(return_value=client)),
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return entry, client.set_control_values


def _switch_entries(hass: HomeAssistant, entry_id: str) -> dict[str, er.RegistryEntry]:
    """Return switch registry entries keyed by translation_key."""
    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry_id)
    return {
        entry.translation_key: entry
        for entry in entries
        if entry.domain == SWITCH_DOMAIN and entry.translation_key is not None
    }


def _assert_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    """Assert that an entity exists and has the expected state."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected


async def test_ac2959_auto_plus_switch_registered_when_key_reported(hass: HomeAssistant) -> None:
    """AC2959 registers Auto+ switch alongside child lock when D03180 is present."""
    entry, _ = await _setup_entry_for_model(
        hass,
        "AC2959",
        {"pwr": "1", "mode": "AG", "cl": False, PhilipsApi.NEW2_AUTO_PLUS_AI: 1},
    )

    switches = _switch_entries(hass, entry.entry_id)
    assert set(switches) == {"child_lock", "auto_plus"}
    _assert_state(hass, switches["auto_plus"].entity_id, STATE_ON)


async def test_ac2959_auto_plus_switch_toggle_writes_d03180(hass: HomeAssistant) -> None:
    """Turning AC2959 Auto+ off and on writes D03180 = 0 and 1."""
    entry, set_control_values = await _setup_entry_for_model(
        hass,
        "AC2959",
        {"pwr": "1", "mode": "AG", "cl": False, PhilipsApi.NEW2_AUTO_PLUS_AI: 1},
    )
    entity_id = _switch_entries(hass, entry.entry_id)["auto_plus"].entity_id

    await hass.services.async_call(SWITCH_DOMAIN, "turn_off", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    await hass.async_block_till_done()
    set_control_values.assert_awaited_with(data={PhilipsApi.NEW2_AUTO_PLUS_AI: 0})
    _assert_state(hass, entity_id, STATE_OFF)

    await hass.services.async_call(SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    await hass.async_block_till_done()
    set_control_values.assert_awaited_with(data={PhilipsApi.NEW2_AUTO_PLUS_AI: 1})
    _assert_state(hass, entity_id, STATE_ON)


async def test_ac2959_auto_plus_switch_tracks_status_pushes(hass: HomeAssistant) -> None:
    """Coordinator pushes for D03180 (0 and 1) update AC2959 Auto+ switch state."""
    base_status = {"pwr": "1", "mode": "AG", "cl": False}
    entry, _ = await _setup_entry_for_model(
        hass,
        "AC2959",
        {**base_status, PhilipsApi.NEW2_AUTO_PLUS_AI: 1},
    )
    entity_id = _switch_entries(hass, entry.entry_id)["auto_plus"].entity_id

    entry.runtime_data.async_set_updated_data({**base_status, PhilipsApi.NEW2_AUTO_PLUS_AI: 0})
    await hass.async_block_till_done()
    _assert_state(hass, entity_id, STATE_OFF)

    entry.runtime_data.async_set_updated_data({**base_status, PhilipsApi.NEW2_AUTO_PLUS_AI: 1})
    await hass.async_block_till_done()
    _assert_state(hass, entity_id, STATE_ON)


async def test_ac2959_auto_plus_switch_omitted_when_key_missing(hass: HomeAssistant) -> None:
    """AC2959 without D03180 in status does not register a non-working Auto+ switch."""
    entry, _ = await _setup_entry_for_model(
        hass,
        "AC2959",
        {"pwr": "1", "mode": "AG", "cl": False},
    )

    assert set(_switch_entries(hass, entry.entry_id)) == {"child_lock"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_ac2959_auto_plus_switch_added_when_key_arrives_after_cached_startup(
    hass: HomeAssistant,
) -> None:
    """AC2959 starting from cached CONF_STATUS adds Auto+ once a later push reports D03180."""
    cached_status = {"pwr": "1", "mode": "AG", "cl": False}
    entry, _ = await _setup_entry_for_model(
        hass,
        "AC2959",
        cached_status,
        options={CONF_UPDATE_WATCHDOG: False},
    )

    assert set(_switch_entries(hass, entry.entry_id)) == {"child_lock"}

    # A push still lacking D03180 leaves the switch unregistered.
    entry.runtime_data.async_set_updated_data({**cached_status, "pm25": 5})
    await hass.async_block_till_done()
    assert set(_switch_entries(hass, entry.entry_id)) == {"child_lock"}

    # First push reporting D03180 dynamically registers the Auto+ switch.
    entry.runtime_data.async_set_updated_data({**cached_status, PhilipsApi.NEW2_AUTO_PLUS_AI: 1})
    await hass.async_block_till_done()
    switches = _switch_entries(hass, entry.entry_id)
    assert set(switches) == {"child_lock", "auto_plus"}
    _assert_state(hass, switches["auto_plus"].entity_id, STATE_ON)

    # Unloading after listener self-unsubscribed must not raise.
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("model", ["AC2936", "AC2939", "AC2958"])
async def test_other_ac29xx_models_do_not_expose_auto_plus_switch(
    hass: HomeAssistant,
    model: str,
) -> None:
    """AC2936, AC2939, and AC2958 remain unchanged and do not register Auto+."""
    entry, _ = await _setup_entry_for_model(
        hass,
        model,
        {"pwr": "1", "mode": "AG", "cl": False, PhilipsApi.NEW2_AUTO_PLUS_AI: 1},
    )

    assert set(_switch_entries(hass, entry.entry_id)) == {"child_lock"}


@pytest.mark.parametrize("model", ["AC3220", "AC4220"])
@pytest.mark.parametrize("has_key", [True, False])
async def test_gen3_auto_plus_switch_respects_status_key(
    hass: HomeAssistant,
    model: str,
    has_key: bool,
) -> None:
    """Existing Gen3 models expose Auto+ when D03180 is present and skip it when absent."""
    status: dict[str, Any] = {"D03102": 1, "D03103": 0, "D03130": 100}
    if has_key:
        status[PhilipsApi.NEW2_AUTO_PLUS_AI] = 1

    entry, _ = await _setup_entry_for_model(hass, model, status)

    assert ("auto_plus" in _switch_entries(hass, entry.entry_id)) is has_key


async def test_cx3120_beep_switch_registered(hass: HomeAssistant) -> None:
    """CX3120 registers the beep switch unconditionally alongside child lock."""
    entry, _ = await _setup_entry_for_model(
        hass,
        "CX3120",
        {PhilipsApi.NEW2_POWER: 1, PhilipsApi.NEW2_CHILD_LOCK: 0},
    )

    switches = _switch_entries(hass, entry.entry_id)
    assert set(switches) == {"child_lock", "beep"}
    beep = switches["beep"]
    assert beep.unique_id == f"CX3120-{TEST_DEVICE_ID}-d03130"
    assert beep.entity_category == "config"
    _assert_state(hass, beep.entity_id, STATE_OFF)


async def test_cx3120_beep_switch_toggle_writes_d03130(hass: HomeAssistant) -> None:
    """Turning CX3120 beep off and on writes D03130 = 0 and 100."""
    entry, set_control_values = await _setup_entry_for_model(
        hass,
        "CX3120",
        {PhilipsApi.NEW2_POWER: 1, PhilipsApi.NEW2_CHILD_LOCK: 0, PhilipsApi.NEW2_BEEP: 100},
    )
    entity_id = _switch_entries(hass, entry.entry_id)["beep"].entity_id

    await hass.services.async_call(SWITCH_DOMAIN, "turn_off", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    await hass.async_block_till_done()
    set_control_values.assert_awaited_with(data={PhilipsApi.NEW2_BEEP: 0})
    _assert_state(hass, entity_id, STATE_OFF)

    await hass.services.async_call(SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True)
    await hass.async_block_till_done()
    set_control_values.assert_awaited_with(data={PhilipsApi.NEW2_BEEP: 100})
    _assert_state(hass, entity_id, STATE_ON)


async def test_cx3120_beep_switch_tracks_status_pushes(hass: HomeAssistant) -> None:
    """Coordinator pushes for D03130 (0 and 100) update CX3120 beep switch state."""
    base_status = {PhilipsApi.NEW2_POWER: 1, PhilipsApi.NEW2_CHILD_LOCK: 0}
    entry, _ = await _setup_entry_for_model(
        hass,
        "CX3120",
        {**base_status, PhilipsApi.NEW2_BEEP: 100},
    )
    entity_id = _switch_entries(hass, entry.entry_id)["beep"].entity_id

    entry.runtime_data.async_set_updated_data({**base_status, PhilipsApi.NEW2_BEEP: 0})
    await hass.async_block_till_done()
    _assert_state(hass, entity_id, STATE_OFF)

    entry.runtime_data.async_set_updated_data({**base_status, PhilipsApi.NEW2_BEEP: 100})
    await hass.async_block_till_done()
    _assert_state(hass, entity_id, STATE_ON)
