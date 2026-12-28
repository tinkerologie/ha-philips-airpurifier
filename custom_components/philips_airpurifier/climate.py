"""Philips Air Purifier climate (heater) platform."""

# Home Assistant re-exports these platform names from the component package
# without __all__; importing them from there is the public API.
# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import SWING_OFF, SWING_ON, ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature

from .const import HEATER_TYPES, SWITCH_OFF, SWITCH_ON, FanAttributes, FanFunction, PhilipsApi, PresetMode
from .entity import PhilipsAirPurifierEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .__init__ import PhilipsAirPurifierConfigEntry
    from .coordinator import PhilipsAirPurifierCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PhilipsAirPurifierConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the climate platform."""
    coordinator = entry.runtime_data
    model_config = coordinator.model_config

    async_add_entities(
        (PhilipsAMF970Heater if kind == PhilipsApi.NEW2_TARGET_TEMP_AMF970 else PhilipsHeater)(coordinator, kind)
        for kind in HEATER_TYPES
        if kind in model_config.heaters
    )


class PhilipsHeater(PhilipsAirPurifierEntity, ClimateEntity):  # pyright: ignore[reportIncompatibleVariableOverride]
    """Philips AirPurifier heater."""

    _attr_native_temperature_unit: str = UnitOfTemperature.CELSIUS
    _attr_hvac_modes: list[HVACMode] = [
        HVACMode.OFF,
        HVACMode.HEAT,
        HVACMode.AUTO,
        HVACMode.FAN_ONLY,
    ]
    _attr_target_temperature_step: float | None = 1.0

    def __init__(
        self,
        coordinator: PhilipsAirPurifierCoordinator,
        kind: str,
    ) -> None:  # pragma: no cover
        """Initialize the heater."""
        super().__init__(coordinator)

        model_config = coordinator.model_config

        self._description = HEATER_TYPES[kind]
        self._attr_translation_key = "pap"

        self._attr_unique_id = f"{coordinator.model}-{coordinator.device_id}-{kind.lower()}"

        self._preset_modes_map = model_config.preset_modes
        self._attr_preset_modes = list(self._preset_modes_map.keys())

        self._power_key = self._description[FanAttributes.POWER]
        self._temperature_target_key = kind.partition("#")[0]

        self._attr_min_temp = self._description[FanAttributes.MIN_TEMPERATURE]
        self._attr_max_temp = self._description[FanAttributes.MAX_TEMPERATURE]
        self._current_temperature_key = self._description[FanAttributes.TEMPERATURE]

        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )

        if model_config.oscillation:
            self._oscillation_key = next(iter(model_config.oscillation))
            self._oscillation_modes = model_config.oscillation[self._oscillation_key]
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [SWING_ON, SWING_OFF]
        else:
            self._oscillation_key = None
            self._oscillation_modes = None

    @property
    def native_target_temperature(self) -> float | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the target temperature."""
        return self._device_status.get(self._temperature_target_key)

    @property
    def native_current_temperature(self) -> float | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the current temperature, reported in tenths of a degree."""
        value = self._device_status.get(self._current_temperature_key)
        if isinstance(value, int | float):
            return value / 10
        return None

    @property
    def hvac_mode(self) -> HVACMode | None:  # pragma: no cover  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the current HVAC mode."""
        if not self.is_on:
            return HVACMode.OFF
        if self.preset_mode == PresetMode.AUTO:  # pragma: no cover
            return HVACMode.AUTO
        if self.preset_mode == PresetMode.VENTILATION:  # pragma: no cover
            return HVACMode.FAN_ONLY
        return HVACMode.HEAT

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:  # pragma: no cover
        """Set the HVAC mode of the heater."""
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode == HVACMode.AUTO:
            await self.async_set_preset_mode(PresetMode.AUTO)
        elif hvac_mode == HVACMode.FAN_ONLY:  # pragma: no cover
            await self.async_set_preset_mode(PresetMode.VENTILATION)
        elif hvac_mode == HVACMode.HEAT:
            await self.async_set_preset_mode(PresetMode.LOW)

    @property
    def preset_mode(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the current preset mode."""
        for preset_mode, status_pattern in self._preset_modes_map.items():
            for k, v in status_pattern.items():
                if self._device_status.get(k) != v:
                    break
            else:
                return preset_mode
        return None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode of the heater."""
        preset_modes = self._attr_preset_modes or []
        if preset_mode not in preset_modes:
            return

        status_pattern = self._preset_modes_map.get(preset_mode)
        if status_pattern:  # pragma: no branch
            await self.coordinator.async_set_control_values(status_pattern)
            self._device_status.update(status_pattern)
            self._handle_coordinator_update()

    @property
    def swing_mode(self) -> str | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return the current swing mode."""
        if not self._oscillation_key or not self._oscillation_modes:
            return None

        value = self._device_status.get(self._oscillation_key)
        if value == self._oscillation_modes[SWITCH_OFF]:
            return SWING_OFF
        return SWING_ON

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set the swing mode of the heater."""
        if not self._oscillation_key or not self._oscillation_modes or swing_mode not in (SWING_ON, SWING_OFF):
            return

        value = self._oscillation_modes[SWITCH_ON] if swing_mode == SWING_ON else self._oscillation_modes[SWITCH_OFF]

        await self.coordinator.async_set_control_value(self._oscillation_key, value)
        self._device_status[self._oscillation_key] = value
        self._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return the device state."""
        return self._device_status.get(self._power_key) != self._description[FanAttributes.OFF]

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the device."""
        await self.coordinator.async_set_control_values({self._power_key: self._description[FanAttributes.ON]})
        self._device_status[self._power_key] = self._description[FanAttributes.ON]
        self._handle_coordinator_update()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the device."""
        await self.coordinator.async_set_control_values({self._power_key: self._description[FanAttributes.OFF]})
        self._device_status[self._power_key] = self._description[FanAttributes.OFF]
        self._handle_coordinator_update()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature."""
        temperature = int(kwargs.get(ATTR_TEMPERATURE, 0))
        target = max(self._attr_min_temp, min(temperature, self._attr_max_temp))

        await self.coordinator.async_set_control_value(self._temperature_target_key, target)
        self._device_status[self._temperature_target_key] = target
        self._handle_coordinator_update()


class PhilipsAMF970Heater(PhilipsHeater):
    """Heat function of the AMF970, which never powers off its other functions."""

    _attr_hvac_modes: list[HVACMode] = [HVACMode.OFF, HVACMode.HEAT]

    @property
    def hvac_mode(self) -> HVACMode | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return heat only while the heat function is active."""
        return HVACMode.HEAT if self.is_on else HVACMode.OFF

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Start or stop the heat function."""
        if hvac_mode == HVACMode.HEAT:
            await self.async_turn_on()
        else:
            await self.async_turn_off()

    @property
    def is_on(self) -> bool | None:  # pyright: ignore[reportIncompatibleVariableOverride]
        """Return whether the powered device is in this function."""
        return (
            self._device_status.get(self._power_key) == self._description[FanAttributes.ON]
            and self._device_status.get(self._description[FanAttributes.FUNCTION])
            == self._description[FanFunction.HEATING]
        )

    async def _async_write(self, values: dict[str, Any]) -> None:
        await self.coordinator.async_set_control_values(values)
        self._device_status.update(values)
        self._handle_coordinator_update()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Power on and select this function."""
        await self._async_write(
            {
                self._power_key: self._description[FanAttributes.ON],
                self._description[FanAttributes.FUNCTION]: self._description[FanFunction.HEATING],
            }
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Return to circulation; do nothing when another function is active."""
        if self.is_on:
            await self._async_write({self._description[FanAttributes.FUNCTION]: self._description[FanAttributes.IDLE]})
