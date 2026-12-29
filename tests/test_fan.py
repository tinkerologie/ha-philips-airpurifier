"""Tests for the Philips AirPurifier fan platform."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.philips_airpurifier.const import (
    CONF_DEVICE_ID,
    CONF_MODEL,
    CONF_STATUS,
    DOMAIN,
    PhilipsApi,
    PresetMode,
)
from custom_components.philips_airpurifier.coordinator import (
    PhilipsAirPurifierCoordinator,
)
from custom_components.philips_airpurifier.fan import PhilipsFan
from custom_components.philips_airpurifier.model import DeviceInformation
from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityFeature,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_OPTION,
    CONF_HOST,
    CONF_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import TEST_DEVICE_ID, TEST_HOST, TEST_MODEL, TEST_NAME

from tests.harness import MockConfigEntry

if TYPE_CHECKING:
    from collections.abc import Generator

ENTITY_ID = "fan.living_room"


async def test_fan_setup(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan entity is created."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


async def test_fan_is_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan is_on property."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON


async def test_fan_turn_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning on the fan."""
    # First turn it off
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_coap_client.reset_mock()

    # Now turn it on
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1"})


async def test_fan_turn_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning off the fan."""
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "0"})


async def test_fan_preset_modes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan preset modes list."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    preset_modes = state.attributes.get("preset_modes")
    assert preset_modes is not None
    assert isinstance(preset_modes, list)
    # AC3858/51 has 6 preset modes
    assert len(preset_modes) == 6
    assert "auto" in preset_modes
    assert "sleep" in preset_modes
    assert "allergy_sleep" in preset_modes
    assert "speed_1" in preset_modes
    assert "speed_2" in preset_modes
    assert "turbo" in preset_modes


async def test_fan_preset_mode_auto(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan preset mode is auto when mode=AG."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    # MOCK_STATUS_GEN1 has pwr="1", mode="AG" which corresponds to auto preset
    preset_mode = state.attributes.get("preset_mode")
    assert preset_mode == "auto"


async def test_fan_set_preset_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting preset mode."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PRESET_MODE: "sleep",
        },
        blocking=True,
    )

    # Sleep preset for AC3858/51: pwr="1", mode="S", om="s"
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1", "mode": "S", "om": "s"})


async def test_fan_turn_on_with_preset(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning on fan with preset mode."""
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PRESET_MODE: "turbo",
        },
        blocking=True,
    )

    # Turbo preset for AC3858/51: pwr="1", mode="T", om="t"
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1", "mode": "T", "om": "t"})


async def test_fan_speed_count(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan speed count."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    # AC3858/51 has 4 speeds: sleep, speed_1, speed_2, turbo
    # percentage_step = 100 / 4 = 25.0
    assert state.attributes.get("percentage_step") == 25.0


async def test_fan_percentage(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan percentage calculation."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    # MOCK_STATUS_GEN1 has pwr="1", mode="AG", om="a" which doesn't match any speed
    # Auto preset is different from speeds, so percentage should be None
    percentage = state.attributes.get("percentage")
    assert percentage is None


async def test_fan_set_percentage(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting fan percentage."""
    # Set to 50% (should map to speed_1 or speed_2)
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PERCENTAGE: 50,
        },
        blocking=True,
    )

    # With 4 speeds, 50% maps to speed_1 (2nd of 4 speeds)
    # speed_1 for AC3858/51: pwr="1", mode="M", om="1"
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1", "mode": "M", "om": "1"})


async def test_fan_set_percentage_zero(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting fan percentage to zero turns off the fan."""
    # Reset mock to clear any previous calls
    mock_coap_client.reset_mock()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PERCENTAGE: 0,
        },
        blocking=True,
    )

    # Setting to 0% should turn off the fan via set_control_values
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "0"})


async def test_fan_supported_features(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan supported features."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    supported_features = state.attributes.get("supported_features")
    assert supported_features is not None

    # AC3858/51 should support: PRESET_MODE, TURN_OFF, TURN_ON, SET_SPEED
    # No OSCILLATE support for this model
    expected_features = (
        FanEntityFeature.PRESET_MODE | FanEntityFeature.TURN_OFF | FanEntityFeature.TURN_ON | FanEntityFeature.SET_SPEED
    )
    assert supported_features == expected_features

    # Verify no oscillate feature
    assert not (supported_features & FanEntityFeature.OSCILLATE)


async def test_fan_unique_id(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan unique ID format."""
    entity_registry = er.async_get(hass)
    entry = entity_registry.async_get(ENTITY_ID)

    assert entry is not None
    assert entry.unique_id == f"{TEST_MODEL}-{TEST_DEVICE_ID}"


async def test_fan_turn_on_with_percentage(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test turning on fan with percentage."""
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PERCENTAGE: 100,
        },
        blocking=True,
    )

    # 100% should map to turbo (last speed)
    # turbo for AC3858/51: pwr="1", mode="T", om="t"
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1", "mode": "T", "om": "t"})


async def test_fan_set_preset_mode_allergy_sleep(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting allergy_sleep preset mode."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            ATTR_ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PRESET_MODE: "allergy_sleep",
        },
        blocking=True,
    )

    # allergy_sleep preset for AC3858/51: pwr="1", mode="AS", om="as"
    mock_coap_client.set_control_values.assert_called_with(data={"pwr": "1", "mode": "AS", "om": "as"})


async def test_fan_attributes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test fan entity attributes."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None

    # Verify all expected attributes are present
    assert "preset_modes" in state.attributes
    assert "preset_mode" in state.attributes
    assert "percentage_step" in state.attributes
    assert "supported_features" in state.attributes


@pytest.fixture
def mock_no_fan_coap_client() -> Generator[AsyncMock]:
    """Return mocked client for a model that should not create fan entity."""
    status = {
        "D03102": 1,
        "D0310C": 0,
        "D03125": 45,
        "D03128": 50,
        "D0312A": "0",
        "D0312D": 100,
        "D03103": 0,
        "DeviceId": "nofan-device",
        "name": "No Fan",
        "modelid": "HU1510",
    }
    client = AsyncMock()
    client.get_status = AsyncMock(return_value=(status, 60))
    client.set_control_values = AsyncMock()
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()
    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
        # HU1510 uses a status nudge (push-only firmware): the initial refresh
        # hands off the nudge CoAP session as the coordinator client.
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(status, client)),
        ),
    ):
        mock_client_cls.create = AsyncMock(return_value=client)
        yield client


async def test_no_fan_entity_when_model_disables_fan(
    hass: HomeAssistant,
    mock_no_fan_coap_client: AsyncMock,
) -> None:
    """Test no fan entity is created when create_fan is False."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HU1510 No Fan",
        data={
            "host": "192.168.1.111",
            CONF_MODEL: "HU1510",
            "name": "No Fan",
            CONF_DEVICE_ID: "nofan-device",
            CONF_STATUS: {
                "D03102": 1,
                "D0310C": 0,
                "D03125": 45,
                "D03128": 50,
                "D0312A": "0",
                "D0312D": 100,
                "D03103": 0,
            },
        },
        unique_id="nofan-device",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert all(entity.domain != FAN_DOMAIN for entity in entries)


def _make_fan_entity(model: str, data: dict[str, str | int]) -> tuple[PhilipsFan, PhilipsAirPurifierCoordinator]:
    """Create fan entity for direct branch testing."""
    coordinator = PhilipsAirPurifierCoordinator(
        AsyncMock(),
        AsyncMock(),
        "192.168.1.140",
        DeviceInformation(
            model=model,
            name="Fan Branch",
            device_id="fan-branch-id",
            host="192.168.1.140",
        ),
    )
    coordinator.data = data
    coordinator.async_set_control_value = AsyncMock()
    coordinator.async_set_control_values = AsyncMock()
    return PhilipsFan(coordinator), coordinator


async def test_fan_invalid_preset_mode_noop() -> None:
    """Test invalid preset mode does not call coordinator."""
    entity, coordinator = _make_fan_entity("AC3858/51", {"pwr": "1", "mode": "AG", "om": "a"})

    await entity.async_set_preset_mode("invalid")

    coordinator.async_set_control_values.assert_not_called()


async def test_fan_oscillating_status_none_branch() -> None:
    """Test oscillating returns None when oscillation key is missing in status."""
    entity, _ = _make_fan_entity("CX3120", {"D03102": 1, "D0310A": 3, "D0310C": 0})
    assert entity.oscillating is None


async def test_fan_oscillating_none_when_no_oscillation_config() -> None:
    """Test oscillating returns None for models without oscillation support."""
    entity, _ = _make_fan_entity("AC3858/51", {"pwr": "1", "mode": "AG", "om": "a"})
    assert entity.oscillating is None


async def test_fan_oscillate_branches() -> None:
    """Test oscillate updates control value for models with oscillation."""
    entity, coordinator = _make_fan_entity(
        "CX3120",
        {"D03102": 1, "D0310A": 3, "D0310C": 0, "D0320F": 0},
    )
    entity._handle_coordinator_update = lambda: None

    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 45)

    coordinator.async_set_control_value.reset_mock()
    await entity.async_oscillate(False)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 0)


async def test_fan_oscillate_cx5120() -> None:
    """CX5120 starts swinging on 17222 and then reports 17920, which reads as oscillating."""
    entity, coordinator = _make_fan_entity(
        "CX5120",
        {"D03102": 1, "D0310A": 3, "D0310C": 0, "D0320F": 0},
    )
    entity._handle_coordinator_update = lambda: None

    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 17222)

    entity._device_status["D0320F"] = 17920
    assert entity.oscillating is True


async def test_fan_oscillate_noop_without_oscillation() -> None:
    """Test oscillate is a no-op when model has no oscillation map."""
    entity, coordinator = _make_fan_entity("AC3858/51", {"pwr": "1", "mode": "AG", "om": "a"})
    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_not_called()


async def test_fan_amf870_supports_oscillate() -> None:
    """Test the AMF870 fan exposes the oscillate feature."""
    entity, _ = _make_fan_entity("AMF870", {"D03102": 1, "D0310C": 2, "D0320F": 0})
    assert entity.supported_features & FanEntityFeature.OSCILLATE


async def test_fan_oscillate_restores_last_angle() -> None:
    """Test oscillating back on restores the angle the device last reported."""
    entity, coordinator = _make_fan_entity(
        "AMF870",
        {"D03102": 1, "D0310C": 2, "D0320F": 350},
    )
    entity._handle_coordinator_update = lambda: None

    # Reading the state records the rotation angle reported by the device.
    assert entity.oscillating is True

    await entity.async_oscillate(False)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 0)
    assert entity.oscillating is False

    coordinator.async_set_control_value.reset_mock()
    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 350)


async def test_fan_oscillate_captures_angle_without_state_read() -> None:
    """Test switching off captures an angle the oscillating property never saw."""
    entity, coordinator = _make_fan_entity(
        "AMF870",
        {"D03102": 1, "D0310C": 2, "D0320F": 60},
    )
    entity._handle_coordinator_update = lambda: None

    # `oscillating` is deliberately not read here: the device reported 60 and
    # Home Assistant has not written the fan state since.
    await entity.async_oscillate(False)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 0)

    coordinator.async_set_control_value.reset_mock()
    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 60)


async def test_fan_oscillate_prefers_newest_reported_angle() -> None:
    """Test a newer device angle supersedes the previously cached one."""
    entity, coordinator = _make_fan_entity(
        "AMF870",
        {"D03102": 1, "D0310C": 2, "D0320F": 60},
    )
    entity._handle_coordinator_update = lambda: None

    assert entity.oscillating is True  # caches 60

    # The angle is changed on the device itself and pushed to the coordinator.
    coordinator.data["D0320F"] = 180

    await entity.async_oscillate(False)
    coordinator.async_set_control_value.reset_mock()
    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 180)


async def test_fan_oscillate_falls_back_to_default_angle() -> None:
    """Test oscillating on uses the configured value when no angle is known."""
    entity, coordinator = _make_fan_entity(
        "AMF870",
        {"D03102": 1, "D0310C": 2, "D0320F": 0},
    )
    entity._handle_coordinator_update = lambda: None

    assert entity.oscillating is False

    await entity.async_oscillate(True)
    coordinator.async_set_control_value.assert_awaited_with("D0320F", 90)


async def _setup_fan_entry_for_model(
    hass: HomeAssistant,
    model: str,
    status: dict[str, Any],
) -> tuple[MockConfigEntry, AsyncMock, str, str]:
    """Set up an integration entry for a model and return entry, control mock, fan ID, and fan_mode select ID."""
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

    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    fan_entity_id = next(e.entity_id for e in entries if e.domain == FAN_DOMAIN)
    fan_mode_entity_id = next(
        e.entity_id for e in entries if e.domain == SELECT_DOMAIN and e.translation_key == "fan_mode"
    )
    return entry, client.set_control_values, fan_entity_id, fan_mode_entity_id


async def test_ac3059_exposes_and_sets_allergy_sleep_preset(hass: HomeAssistant) -> None:
    """AC3059 exposes allergy_sleep in fan and fan_mode select and preserves existing presets and speeds."""
    _, set_control_values, fan_entity_id, fan_mode_entity_id = await _setup_fan_entry_for_model(
        hass,
        "AC3059",
        {PhilipsApi.POWER: "1", PhilipsApi.MODE: "AG", PhilipsApi.SPEED: "s"},
    )

    expected_presets = [
        PresetMode.AUTO,
        PresetMode.SLEEP,
        PresetMode.SLEEP_ALLERGY,
        PresetMode.SPEED_1,
        PresetMode.SPEED_2,
        PresetMode.TURBO,
    ]
    fan_state = hass.states.get(fan_entity_id)
    assert fan_state is not None
    assert fan_state.attributes.get("preset_modes") == expected_presets
    assert fan_state.attributes.get("percentage_step") == 25

    select_state = hass.states.get(fan_mode_entity_id)
    assert select_state is not None
    assert select_state.attributes.get("options") == expected_presets

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {ATTR_ENTITY_ID: fan_entity_id, FanServiceArgument.PRESET_MODE: PresetMode.SLEEP_ALLERGY},
        blocking=True,
    )
    await hass.async_block_till_done()

    set_control_values.assert_awaited_with(
        data={PhilipsApi.POWER: "1", PhilipsApi.MODE: "AS", PhilipsApi.SPEED: "as"},
    )
    fan_state = hass.states.get(fan_entity_id)
    assert fan_state is not None
    assert fan_state.attributes.get("preset_mode") == PresetMode.SLEEP_ALLERGY


async def test_ac3059_fan_mode_select_allergy_sleep_and_push_updates(hass: HomeAssistant) -> None:
    """Selecting allergy_sleep via fan_mode select writes mode AS/as and coordinator pushes update both entities."""
    entry, set_control_values, fan_entity_id, fan_mode_entity_id = await _setup_fan_entry_for_model(
        hass,
        "AC3059",
        {PhilipsApi.POWER: "1", PhilipsApi.MODE: "AG", PhilipsApi.SPEED: "s"},
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        "select_option",
        {ATTR_ENTITY_ID: fan_mode_entity_id, ATTR_OPTION: PresetMode.SLEEP_ALLERGY},
        blocking=True,
    )
    await hass.async_block_till_done()

    set_control_values.assert_awaited_with(
        data={PhilipsApi.POWER: "1", PhilipsApi.MODE: "AS", PhilipsApi.SPEED: "as"},
    )

    entry.runtime_data.async_set_updated_data(
        {PhilipsApi.POWER: "1", PhilipsApi.MODE: "S", PhilipsApi.SPEED: "s"},
    )
    await hass.async_block_till_done()
    entry.runtime_data.async_set_updated_data(
        {PhilipsApi.POWER: "1", PhilipsApi.MODE: "AS", PhilipsApi.SPEED: "as"},
    )
    await hass.async_block_till_done()

    fan_state = hass.states.get(fan_entity_id)
    assert fan_state is not None
    assert fan_state.attributes.get("preset_mode") == PresetMode.SLEEP_ALLERGY
    select_state = hass.states.get(fan_mode_entity_id)
    assert select_state is not None
    assert select_state.state == PresetMode.SLEEP_ALLERGY


async def test_ac3055_omits_allergy_sleep_preset(hass: HomeAssistant) -> None:
    """AC3055 remains unchanged and does not expose allergy_sleep."""
    _, _, fan_entity_id, fan_mode_entity_id = await _setup_fan_entry_for_model(
        hass,
        "AC3055",
        {PhilipsApi.POWER: "1", PhilipsApi.MODE: "AG", PhilipsApi.SPEED: "s"},
    )

    fan_state = hass.states.get(fan_entity_id)
    assert fan_state is not None
    assert PresetMode.SLEEP_ALLERGY not in fan_state.attributes.get("preset_modes", [])

    select_state = hass.states.get(fan_mode_entity_id)
    assert select_state is not None
    assert PresetMode.SLEEP_ALLERGY not in select_state.attributes.get("options", [])
