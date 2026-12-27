"""The Philips AirPurifier component."""

import ipaddress
import logging
import re
from typing import Any

from philips_airctrl import CoAPClient
import probatio

from homeassistant import config_entries, data_entry_flow, exceptions
from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import PhilipsAirPurifierConfigEntry
from .client import (
    async_fetch_device_info,
    async_fetch_status,
    async_fetch_status_with_nudge,
)
from .const import (
    CONF_DEVICE_ID,
    CONF_MAC,
    CONF_MISSED_PACKAGE_COUNT,
    CONF_MODEL,
    CONF_STATUS,
    CONF_UPDATE_WATCHDOG,
    DOMAIN,
    MAX_MISSED_PACKAGE_COUNT,
    MIN_MISSED_PACKAGE_COUNT,
    PhilipsApi,
)
from .device_models import DEVICE_MODELS, get_model_config
from .helpers import extract_model, extract_name
from .model import DeviceModelConfig

_LOGGER = logging.getLogger(__name__)


def _is_ip_address(host: str) -> bool:
    """Return True if host is an IPv4 or IPv6 literal, False for DNS hostnames."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_locally_administered_mac(mac: str) -> bool:
    """Return True if the MAC has the IEEE 802 locally administered bit set.

    Wi-Fi repeaters, mesh bridges, and proxy-ARP gateways frequently present
    locally administered MACs (bit 1 of the first octet set) that can be shared
    across unrelated devices, making them unsafe as device identities (#230).
    """
    try:
        first_octet = int(format_mac(mac).split(":", 1)[0], 16)
    except ValueError:
        return False
    return bool(first_octet & 0x02)


def host_valid(host: str) -> bool:
    """Return True if hostname or IP address is valid."""
    if _is_ip_address(host):
        return True
    disallowed = re.compile(r"[^a-zA-Z\d\-]")
    return all(x and not disallowed.search(x) for x in host.split("."))


class PhilipsAirPurifierConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle config flow for Philips AirPurifier."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: PhilipsAirPurifierConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Create the options flow."""
        return PhilipsAirPurifierOptionsFlow()

    def __init__(self) -> None:
        """Initialize."""
        self._host: str | None = None
        self._mac: str | None = None
        self._model: Any = None
        self._name: Any = None
        self._device_id: str | None = None
        self._wifi_version: Any = None
        self._status: Any = None

    def _get_schema(self, user_input: dict[str, Any]) -> probatio.Schema:
        """Provide schema for user input."""
        return probatio.Schema({probatio.Required(CONF_HOST, default=user_input.get(CONF_HOST, "")): cv.string})

    async def _async_probe_host(self, host: str) -> dict[str, Any]:
        """Fetch status from host and validate basic connectivity."""
        if not host_valid(host):
            raise InvalidHost

        self._host = host
        _LOGGER.debug("trying to configure host: %s", self._host)

        try:
            _LOGGER.debug("trying to get status")
            status = await async_fetch_status(
                host,
                connect_timeout=30,
                status_timeout=30,
                create_client=CoAPClient.create,
            )
            _LOGGER.debug("got status")
            return status
        except TimeoutError:
            # Some firmwares never answer a status read and only push status on a
            # state change. Identify the model via the plaintext sys/dev/info
            # resource and, if it declares a status nudge, retry with that.
            nudged = await self._async_probe_host_with_nudge(host)
            if nudged is not None:
                return nudged
            _LOGGER.warning(r"Timeout, host %s doesn't answer", self._host)
            raise
        except Exception as ex:
            _LOGGER.warning(r"Failed to connect: %s", ex)
            raise CannotConnect from ex

    async def _async_probe_host_with_nudge(self, host: str) -> dict[str, Any] | None:
        """Retry the status read with a nudge for devices that need one.

        Returns the status dict on success, or None if the device's model does
        not declare a status nudge (so the caller falls back to the timeout).
        """
        try:
            info = await async_fetch_device_info(host)
        except Exception as ex:  # noqa: BLE001 - device info probe may fail with any CoAP/network error
            _LOGGER.debug("Could not read sys/dev/info from %s: %s", host, ex)
            return None

        # sys/dev/info reports the model under the plaintext "modelid" key.
        model = str(info.get(PhilipsApi.MODEL_ID, ""))[:9]
        config = DEVICE_MODELS.get(model) or DEVICE_MODELS.get(model[:6])
        if config is None or config.status_nudge is None:
            return None

        _LOGGER.info("Status read timed out for %s; retrying with nudge", model)
        try:
            return await async_fetch_status_with_nudge(
                host,
                config.status_nudge,
                connect_timeout=30,
                status_timeout=30,
                create_client=CoAPClient.create,
            )
        except Exception as ex:  # noqa: BLE001 - nudge fallback may fail with any CoAP/network error
            _LOGGER.warning("Nudge-based status read failed for %s: %s", host, ex)
            return None

    def _async_find_matching_entry(self) -> PhilipsAirPurifierConfigEntry | None:
        """Find an existing entry for the discovered device by MAC or host."""
        for entry in self._async_current_entries(include_ignore=False):
            if self._mac and entry.data.get(CONF_MAC) == self._mac:
                return entry
            if entry.data.get(CONF_HOST) == self._host:
                return entry
        return None

    async def _async_verify_candidate_host(
        self,
        host: str,
        expected_device_id: str | None,
    ) -> bool:
        """Verify that a candidate IP responds as the expected Philips device.

        Uses the plaintext ``sys/dev/info`` resource (no encrypted sync
        handshake) so push-only firmware is supported and the existing entry's
        active CoAP session on the old IP is never disturbed (issue #230).
        """
        try:
            info = await async_fetch_device_info(host)
        except Exception as ex:  # noqa: BLE001 - candidate probe may fail with any network/CoAP error
            _LOGGER.debug(
                "Ignoring DHCP IP update candidate %s; device info probe failed: %s",
                host,
                ex,
            )
            return False

        detected_device_id = info.get(PhilipsApi.DEVICE_ID) or info.get(CONF_DEVICE_ID)
        if not expected_device_id or detected_device_id != expected_device_id:
            _LOGGER.debug(
                "Ignoring DHCP IP update candidate %s; device_id %s does not match expected %s",
                host,
                detected_device_id,
                expected_device_id,
            )
            return False
        return True

    def _build_discovery_updates(
        self,
        entry: config_entries.ConfigEntry | None,
    ) -> dict[str, Any]:
        """Build DNS-preserving host/MAC updates for an existing entry."""
        updates: dict[str, Any] = {}
        if entry is None or _is_ip_address(str(entry.data.get(CONF_HOST, ""))):
            updates[CONF_HOST] = self._host
        if self._mac:
            updates[CONF_MAC] = self._mac
        return updates

    def _async_update_existing_entry(self, entry: PhilipsAirPurifierConfigEntry) -> None:
        """Update host and MAC of an existing entry from discovery info."""
        updates = self._build_discovery_updates(entry)
        if not updates or all(entry.data.get(key) == value for key, value in updates.items()):
            return
        _LOGGER.debug(
            "Updating entry %s with %s",
            entry.entry_id,
            updates,
        )
        self.hass.config_entries.async_update_entry(  # pyright: ignore[reportUnknownMemberType]
            entry, data={**entry.data, **updates}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Handle initial step of auto discovery flow."""
        _LOGGER.debug("async_step_dhcp: called, found: %s", discovery_info)

        self._host = discovery_info.ip
        # Capture universally administered MACs so the device is registered with
        # a network-MAC connection, enabling DHCP re-discovery after an IP change
        # (issue #8). Ignore locally administered MACs (repeater/proxy-ARP) that
        # can be shared across unrelated devices (issue #230).
        if discovery_info.macaddress:
            formatted_mac = format_mac(discovery_info.macaddress)
            if not _is_locally_administered_mac(formatted_mac):
                self._mac = formatted_mac
        _LOGGER.debug("trying to configure host: %s (mac: %s)", self._host, self._mac)

        # Match the discovery against existing entries by MAC (stable across
        # IP changes) or host before opening a full CoAP status probe.
        if (entry := self._async_find_matching_entry()) is not None:
            entry_host = str(entry.data.get(CONF_HOST, ""))
            if (
                _is_ip_address(entry_host)
                and self._host != entry_host
                and not await self._async_verify_candidate_host(
                    self._host,
                    entry.data.get(CONF_DEVICE_ID) or entry.unique_id,
                )
            ):
                return self.async_abort(reason="cannot_connect")
            self._async_update_existing_entry(entry)
            return self.async_abort(reason="already_configured")

        # let's try and connect to an AirPurifier
        try:
            status = await self._async_probe_host(self._host)

            # Log the keys from the fetched status payload for debugging.
            _LOGGER.debug("status keys for host %s: %s", self._host, list(status.keys()))

        except TimeoutError:
            _LOGGER.warning(
                r"Timeout, host %s looks like a Philips AirPurifier but doesn't answer, aborting",
                self._host,
            )
            return self.async_abort(reason="cannot_connect")

        except InvalidHost, CannotConnect:
            return self.async_abort(reason="cannot_connect")

        # autodetect model
        self._model = extract_model(status)

        # autodetect Wifi version
        self._wifi_version = status.get(PhilipsApi.WIFI_VERSION)

        self._name = extract_name(status)
        self._device_id = status[PhilipsApi.DEVICE_ID]
        _LOGGER.debug(
            "Detected host %s as model %s with name: %s and firmware %s",
            self._host,
            self._model,
            self._name,
            self._wifi_version,
        )
        self._status = status

        # check if model is supported
        model_long = self._model + " " + self._wifi_version.split("@")[0]
        model = self._model
        model_family = self._model[:6]

        if model in DEVICE_MODELS:
            _LOGGER.info("Model %s supported", model)
            self._model = model
        elif model_long in DEVICE_MODELS:
            _LOGGER.info("Model %s supported", model_long)
            self._model = model_long
        elif model_family in DEVICE_MODELS:
            _LOGGER.info("Model family %s supported", model_family)
            self._model = model_family
        else:
            _LOGGER.warning(
                "Model %s of family %s not supported in DHCP discovery",
                model,
                model_family,
            )
            return self.async_abort(reason="model_unsupported")

        # use the device ID as unique_id
        unique_id = str(self._device_id)
        _LOGGER.debug("async_step_dhcp: unique_id=%s", unique_id)

        # set the unique id for the entry, abort if it already exists.
        # Update the stored host (when IP-based) and MAC so a re-discovered
        # device with a new IP keeps working without overwriting DNS hostnames.
        await self.async_set_unique_id(unique_id)
        existing_entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN,
            unique_id,
        )
        updates = self._build_discovery_updates(existing_entry)
        self._abort_if_unique_id_configured(updates=updates or None)

        # store the data for the next step to get confirmation
        self.context.update(
            {
                "title_placeholders": {
                    CONF_NAME: self._model + " " + self._name,
                }
            }
        )

        # show the confirmation form to the user
        _LOGGER.debug("waiting for async_step_confirm")
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm the dhcp discovered data."""
        _LOGGER.debug("async_step_confirm called with user_input: %s", user_input)

        # user input was provided, so check and save it
        if user_input is not None:
            _LOGGER.debug(
                "entered creation for model %s with name '%s' at %s",
                self._model,
                self._name,
                self._host,
            )
            user_input[CONF_MODEL] = self._model
            user_input[CONF_NAME] = self._name
            user_input[CONF_DEVICE_ID] = self._device_id
            user_input[CONF_HOST] = self._host
            user_input[CONF_STATUS] = self._status
            if self._mac:
                user_input[CONF_MAC] = self._mac

            config_entry_name = f"{self._model} {self._name}"

            return self.async_create_entry(title=config_entry_name, data=user_input)

        _LOGGER.debug("showing confirmation form")
        # show the form to the user
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"model": self._model, "name": self._name},
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle initial step of user config flow."""
        errors: dict[str, str] = {}
        config_entry_data = user_input

        # user input was provided, so check and save it
        if config_entry_data is not None:
            try:
                host_input = config_entry_data[CONF_HOST]
                if not isinstance(host_input, str):
                    raise InvalidHost  # pragma: no cover

                # Don't probe a device that is already configured at this
                # host: the purifiers only serve a single CoAP client, so a
                # probe can disrupt the active connection.
                self._async_abort_entries_match({CONF_HOST: host_input})

                status = await self._async_probe_host(host_input)

                # autodetect model
                self._model = extract_model(status)

                # autodetect Wifi version
                self._wifi_version = status.get(PhilipsApi.WIFI_VERSION)

                self._name = extract_name(status)
                self._device_id = status[PhilipsApi.DEVICE_ID]
                config_entry_data[CONF_MODEL] = self._model
                config_entry_data[CONF_NAME] = self._name
                config_entry_data[CONF_DEVICE_ID] = self._device_id
                config_entry_data[CONF_HOST] = self._host
                config_entry_data[CONF_STATUS] = status

                _LOGGER.debug(
                    "Detected host %s as model %s with name: %s and firmware: %s",
                    self._host,
                    self._model,
                    self._name,
                    self._wifi_version,
                )

                # check if model is supported
                model_long = self._model + " " + self._wifi_version.split("@")[0]
                model = self._model
                model_family = self._model[:6]

                if model in DEVICE_MODELS:
                    _LOGGER.info("Model %s supported", model)
                    config_entry_data[CONF_MODEL] = model
                elif model_long in DEVICE_MODELS:
                    _LOGGER.info("Model %s supported", model_long)
                    config_entry_data[CONF_MODEL] = model_long
                elif model_family in DEVICE_MODELS:
                    _LOGGER.info("Model family %s supported", model_family)
                    config_entry_data[CONF_MODEL] = model_family
                else:
                    _LOGGER.warning(
                        "Model %s of family %s not supported in user discovery",
                        model,
                        model_family,
                    )
                    return self.async_abort(reason="model_unsupported")

                # use the device ID as unique_id
                config_entry_unique_id = self._device_id
                config_entry_name = f"{self._model} {self._name}"

                # set the unique id for the entry, abort if it already exists
                await self.async_set_unique_id(config_entry_unique_id)
                self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})

                # compile a name and return the config entry
                return self.async_create_entry(title=config_entry_name, data=config_entry_data)

            except InvalidHost:
                errors[CONF_HOST] = "invalid_host"
            except TimeoutError, CannotConnect:
                errors[CONF_HOST] = "cannot_connect"

        if config_entry_data is None:
            config_entry_data = {}

        # no user_input so far
        schema = self._get_schema(config_entry_data)

        # show the form to the user
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle reconfiguration to update host while keeping device identity."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()

        if user_input is not None:
            host_input = user_input.get(CONF_HOST)
            if not isinstance(host_input, str):
                errors[CONF_HOST] = "invalid_host"  # pragma: no cover
            else:
                try:
                    status = await self._async_probe_host(host_input)
                    detected_device_id = status.get(PhilipsApi.DEVICE_ID)
                    if detected_device_id != entry.data.get(CONF_DEVICE_ID):
                        return self.async_abort(reason="different_device")

                    existing_mac = entry.data.get(CONF_MAC)
                    if isinstance(existing_mac, str) and _is_locally_administered_mac(existing_mac):
                        new_data = {k: v for k, v in entry.data.items() if k != CONF_MAC}
                        new_data[CONF_HOST] = host_input
                        new_data[CONF_STATUS] = status
                        return self.async_update_reload_and_abort(  # pyright: ignore[reportUnknownMemberType]
                            entry, data=new_data
                        )

                    return self.async_update_reload_and_abort(  # pyright: ignore[reportUnknownMemberType]
                        entry,
                        data_updates={CONF_HOST: host_input, CONF_STATUS: status},
                    )
                except InvalidHost:
                    errors[CONF_HOST] = "invalid_host"
                except TimeoutError, CannotConnect:
                    errors[CONF_HOST] = "cannot_connect"

        schema = self._get_schema({CONF_HOST: entry.data.get(CONF_HOST, "")})
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)


class InvalidHost(exceptions.HomeAssistantError):
    """Error to indicate that hostname/IP address is invalid."""


class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate that the device could not be reached."""


_OPTIONS_STANDARD_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_UPDATE_WATCHDOG, default=True): selector.BooleanSelector(),  # pyright: ignore[reportUnknownMemberType]
        data_entry_flow.Required(
            CONF_MISSED_PACKAGE_COUNT,
            visible={"field": CONF_UPDATE_WATCHDOG, "value": True},
        ): probatio.All(
            selector.NumberSelector(  # pyright: ignore[reportUnknownMemberType]
                selector.NumberSelectorConfig(
                    min=MIN_MISSED_PACKAGE_COUNT,
                    max=MAX_MISSED_PACKAGE_COUNT,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement="intervals",
                    translation_key=CONF_MISSED_PACKAGE_COUNT,
                )
            ),
            probatio.Coerce(int),
        ),
    }
)

_OPTIONS_NUDGE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_UPDATE_WATCHDOG, default=True): selector.BooleanSelector(),  # pyright: ignore[reportUnknownMemberType]
    }
)


class PhilipsAirPurifierOptionsFlow(OptionsFlowWithReload):
    """Handle Philips AirPurifier options."""

    def _model_config(self) -> DeviceModelConfig:
        """Return the model configuration for this config entry."""
        return get_model_config(str(self.config_entry.data.get(CONF_MODEL, "")))

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage Philips AirPurifier options."""
        model_config = self._model_config()
        if model_config.status_nudge:
            return await self.async_step_nudge(user_input)

        if user_input is not None:
            options = dict(self.config_entry.options)
            options[CONF_UPDATE_WATCHDOG] = user_input[CONF_UPDATE_WATCHDOG]
            if CONF_MISSED_PACKAGE_COUNT in user_input:
                threshold = int(user_input[CONF_MISSED_PACKAGE_COUNT])
                if threshold == model_config.missed_package_count:
                    options.pop(CONF_MISSED_PACKAGE_COUNT, None)
                else:
                    options[CONF_MISSED_PACKAGE_COUNT] = threshold
            return self.async_create_entry(data=options)

        suggested_values = {
            CONF_UPDATE_WATCHDOG: self.config_entry.options.get(CONF_UPDATE_WATCHDOG, True),
            CONF_MISSED_PACKAGE_COUNT: self.config_entry.options.get(
                CONF_MISSED_PACKAGE_COUNT,
                model_config.missed_package_count,
            ),
        }
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_OPTIONS_STANDARD_SCHEMA, suggested_values),
        )

    async def async_step_nudge(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage watchdog options for status-nudge models."""
        if user_input is not None:
            options = dict(self.config_entry.options)
            options[CONF_UPDATE_WATCHDOG] = user_input[CONF_UPDATE_WATCHDOG]
            return self.async_create_entry(data=options)

        suggested_values = {
            CONF_UPDATE_WATCHDOG: self.config_entry.options.get(CONF_UPDATE_WATCHDOG, True),
        }
        return self.async_show_form(
            step_id="nudge",
            data_schema=self.add_suggested_values_to_schema(_OPTIONS_NUDGE_SCHEMA, suggested_values),
        )
