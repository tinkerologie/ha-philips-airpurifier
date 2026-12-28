"""AMF970: heat and humidify share one register and must not cut the power."""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.philips_airpurifier.climate import PhilipsAMF970Heater
from custom_components.philips_airpurifier.const import SELECT_TYPES, FanModel, PhilipsApi
from custom_components.philips_airpurifier.device_models import DEVICE_MODELS, get_model_config
from custom_components.philips_airpurifier.humidifier import PhilipsAMF970Humidifier
from homeassistant.components.climate import HVACMode

CASES = [
    (PhilipsAMF970Heater, PhilipsApi.NEW2_TARGET_TEMP_AMF970, 3),
    (PhilipsAMF970Humidifier, PhilipsApi.NEW2_HUMIDITY_TARGET_AMF970, 4),
]


def make(cls, kind, **status):
    data = {"D03102": 1, "D0310A": 1, "D0310C": 0, "D0310E": 25, "D03125": 67, "D03128": 50, "D03224": 223, **status}
    coordinator = Mock(
        data=data,
        model="AMF970/10",
        device_id="x",
        mac=None,
        device_name="Test",
        model_config=DEVICE_MODELS[FanModel.AMF970],
        async_set_control_values=AsyncMock(),
        async_set_control_value=AsyncMock(),
    )
    return cls(coordinator, kind), coordinator, data


@pytest.fixture(autouse=True)
def no_state_write():
    with patch("homeassistant.helpers.entity.Entity.async_write_ha_state"):
        yield


def test_registered():
    assert get_model_config("AMF970/10") is DEVICE_MODELS[FanModel.AMF970]
    assert set(SELECT_TYPES[PhilipsApi.NEW2_FUNCTION_AMF970]["options"]) == {1, 2, 3, 4}


@pytest.mark.parametrize(("cls", "kind", "code"), CASES)
async def test_on_and_off_keep_power(cls, kind, code):
    entity, coordinator, data = make(cls, kind, D03102=0)
    assert not entity.is_on
    await entity.async_turn_on()
    coordinator.async_set_control_values.assert_awaited_once_with({"D03102": 1, "D0310A": code})
    assert entity.is_on
    await entity.async_turn_off()
    coordinator.async_set_control_values.assert_awaited_with({"D0310A": 2})
    assert data["D03102"] == 1
    assert not entity.is_on


@pytest.mark.parametrize(("cls", "kind", "code"), CASES)
async def test_off_leaves_other_functions_alone(cls, kind, code):
    for power, mode in ((1, 1), (1, 2), (1, 7 - code), (0, code)):
        entity, coordinator, _ = make(cls, kind, D03102=power, D0310A=mode)
        await entity.async_turn_off()
        coordinator.async_set_control_values.assert_not_awaited()


async def test_climate():
    entity, coordinator, _ = make(PhilipsAMF970Heater, PhilipsApi.NEW2_TARGET_TEMP_AMF970)
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.native_current_temperature == 22.3
    await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert entity.hvac_mode == HVACMode.HEAT
    await entity.async_set_temperature(temperature=24)
    coordinator.async_set_control_value.assert_awaited_once_with("D0310E", 24)
    await entity.async_set_hvac_mode(HVACMode.OFF)
    assert entity.hvac_mode == HVACMode.OFF
