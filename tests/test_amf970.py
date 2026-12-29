"""Tests for AMF970 4-in-1 purifier, fan, heater, and humidifier support."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.philips_airpurifier.const import (
    CONF_DEVICE_ID,
    CONF_MODEL,
    CONF_STATUS,
    DOMAIN,
    FanFunction,
    FanModel,
    PhilipsApi,
)
from custom_components.philips_airpurifier.device_models import DEVICE_MODELS, get_model_config
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityFeature,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.humidifier import (
    DOMAIN as HUMIDIFIER_DOMAIN,
    HumidifierAction,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_HOST,
    CONF_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import TEST_DEVICE_ID, TEST_HOST, TEST_NAME

from tests.harness import MockConfigEntry

AMF970_BASE_STATUS: dict[str, Any] = {
    PhilipsApi.NEW2_MODEL_ID: "AMF970/10",
    PhilipsApi.NEW2_NAME: TEST_NAME,
    PhilipsApi.DEVICE_ID: TEST_DEVICE_ID,
    PhilipsApi.WIFI_VERSION: "AWS_Philips_AIR_Combo@86",
    PhilipsApi.NEW2_POWER: 1,
    PhilipsApi.NEW2_DISPLAY_BACKLIGHT2: 101,
    PhilipsApi.NEW2_MODE_A: 2,
    PhilipsApi.NEW2_MODE_B: 0,
    PhilipsApi.NEW2_TARGET_TEMP: 23,
    PhilipsApi.NEW2_OSCILLATION: 45,
    PhilipsApi.NEW2_TEMPERATURE: 223,
    PhilipsApi.NEW2_HUMIDITY: 44,
    "D03128": 50,
    "D0312A": 0,
    PhilipsApi.NEW2_BEEP: 100,
    PhilipsApi.NEW2_STANDBY_SENSORS: 1,
    PhilipsApi.NEW2_AUTO_PLUS_AI: 1,
    PhilipsApi.NEW2_STATUS_REQUEST: 1,
}


async def _setup_amf970(
    hass: HomeAssistant,
    **status_overrides: Any,
) -> tuple[MockConfigEntry, MagicMock, dict[str, list[er.RegistryEntry]]]:
    """Set up an AMF970/10 config entry via the push-only nudge path."""
    status = {**AMF970_BASE_STATUS, **status_overrides}
    client = MagicMock()
    client.set_control_values = AsyncMock(return_value=True)
    client.set_control_value = AsyncMock(return_value=True)
    client.shutdown = AsyncMock()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: "AMF970/10",
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: dict(status),
        },
        unique_id=f"AMF970-{TEST_DEVICE_ID}",
    )
    entry.add_to_hass(hass)

    with (
        patch("custom_components.philips_airpurifier.CoAPClient.create", AsyncMock(return_value=client)),
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(dict(status), client)),
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_registry = er.async_get(hass)
    by_domain: dict[str, list[er.RegistryEntry]] = {}
    for reg_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        by_domain.setdefault(reg_entry.domain, []).append(reg_entry)

    return entry, client, by_domain


def test_amf970_model_registered() -> None:
    """AMF970/10 resolves to the AMF970 model configuration."""
    assert get_model_config("AMF970/10") is DEVICE_MODELS[FanModel.AMF970]


async def test_amf970_setup_registers_expected_entities(hass: HomeAssistant) -> None:
    """AMF970 registers purifier, heater, humidifier, 4-mode function select, and omits child lock."""
    _, _, entities = await _setup_amf970(hass)

    assert len(entities[FAN_DOMAIN]) == 1
    assert len(entities[CLIMATE_DOMAIN]) == 1
    assert len(entities[HUMIDIFIER_DOMAIN]) == 1
    assert {e.translation_key for e in entities[LIGHT_DOMAIN]} == {"display_backlight"}
    assert {e.translation_key for e in entities[NUMBER_DOMAIN]} == {"oscillation", "target_temperature"}
    assert {e.translation_key for e in entities[SWITCH_DOMAIN]} == {"beep", "standby_sensors", "auto_plus"}
    assert {e.translation_key for e in entities[SELECT_DOMAIN]} == {"preferred_index", "function", "fan_mode"}

    function_select = next(e for e in entities[SELECT_DOMAIN] if e.translation_key == "function")
    state = hass.states.get(function_select.entity_id)
    assert state is not None
    assert state.attributes.get("options") == [
        FanFunction.FAN,
        FanFunction.CIRCULATION,
        FanFunction.HEATING,
        FanFunction.PURIFICATION_HUMIDIFICATION,
    ]


async def test_amf970_climate_controls_heat_without_cutting_power(hass: HomeAssistant) -> None:
    """AMF970 climate turns heat on/off via D0310A, preserves power, sets temperature, and ignores unsupported modes."""
    entry, client, entities = await _setup_amf970(hass, D03102=0, D0310A=2)
    climate_id = entities[CLIMATE_DOMAIN][0].entity_id

    state = hass.states.get(climate_id)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes.get("current_temperature") == 22.3
    assert state.attributes.get("hvac_modes") == [HVACMode.OFF, HVACMode.HEAT]
    assert not (state.attributes.get("supported_features", 0) & ClimateEntityFeature.PRESET_MODE)
    assert state.attributes.get("preset_modes") is None

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_once_with(data={"D03102": 1, "D0310A": 3})
    state = hass.states.get(climate_id)
    assert state is not None
    assert state.state == HVACMode.HEAT

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {ATTR_ENTITY_ID: climate_id, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_with(data={"D0310E": 24})

    # Direct unsupported hvac_mode call must not silently turn heating off.
    climate_entity = hass.data["entity_components"][CLIMATE_DOMAIN].get_entity(climate_id)
    client.set_control_values.reset_mock()
    await climate_entity.async_set_hvac_mode(HVACMode.COOL)
    client.set_control_values.assert_not_awaited()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_once_with(data={"D0310A": 2})
    assert entry.runtime_data.data["D03102"] == 1
    state = hass.states.get(climate_id)
    assert state is not None
    assert state.state == HVACMode.OFF


async def test_amf970_humidifier_controls_humidify_and_action(hass: HomeAssistant) -> None:
    """AMF970 humidifier reports OFF/HUMIDIFYING action, sets humidity target, and keeps power on when turned off."""
    entry, client, entities = await _setup_amf970(hass, D03102=0, D0310A=2)
    humidifier_id = entities[HUMIDIFIER_DOMAIN][0].entity_id

    state = hass.states.get(humidifier_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes.get(HumidifierEntityStateAttribute.ACTION) == HumidifierAction.OFF

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: humidifier_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_once_with(data={"D03102": 1, "D0310A": 4})
    state = hass.states.get(humidifier_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes.get(HumidifierEntityStateAttribute.ACTION) == HumidifierAction.HUMIDIFYING

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {ATTR_ENTITY_ID: humidifier_id, HumidifierServiceArgument.HUMIDITY: 60},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_with(data={"D03128": 60})

    client.set_control_values.reset_mock()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: humidifier_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    client.set_control_values.assert_awaited_once_with(data={"D0310A": 2})
    assert entry.runtime_data.data["D03102"] == 1
    state = hass.states.get(humidifier_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes.get(HumidifierEntityStateAttribute.ACTION) == HumidifierAction.OFF


@pytest.mark.parametrize(
    ("domain", "inactive_states"),
    [
        (CLIMATE_DOMAIN, [(1, 1), (1, 2), (1, 4), (0, 3)]),
        (HUMIDIFIER_DOMAIN, [(1, 1), (1, 2), (1, 3), (0, 4)]),
    ],
)
async def test_amf970_turn_off_leaves_other_functions_alone(
    hass: HomeAssistant,
    domain: str,
    inactive_states: list[tuple[int, int]],
) -> None:
    """Turning off an inactive AMF970 heater or humidifier sends no control write."""
    entry, client, entities = await _setup_amf970(hass)
    entity_id = entities[domain][0].entity_id

    for power, mode in inactive_states:
        entry.runtime_data.async_set_updated_data({**AMF970_BASE_STATUS, "D03102": power, "D0310A": mode})
        await hass.async_block_till_done()
        client.set_control_values.reset_mock()
        await hass.services.async_call(domain, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True)
        await hass.async_block_till_done()
        client.set_control_values.assert_not_awaited()


@pytest.mark.parametrize("reported", [0, 1])
async def test_amf970_status_nudge_restores_d03182(hass: HomeAssistant, reported: int) -> None:
    """AMF970 status nudge toggles D03182 and ends on its last reported value."""
    entry, _, _ = await _setup_amf970(hass, D03182=reported)
    coordinator = entry.runtime_data

    transient, resting = coordinator._build_status_nudge()
    assert resting == ("D03182", reported)
    assert transient == ("D03182", 0 if reported else 1)
