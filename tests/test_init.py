"""Tests for Philips AirPurifier integration setup."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.philips_airpurifier import async_unload_entry
from custom_components.philips_airpurifier.const import (
    CONF_DEVICE_ID,
    CONF_LAST_NUDGE_VALUES,
    CONF_MODEL,
    CONF_STATUS,
    CONF_UPDATE_WATCHDOG,
    DOMAIN,
)
from custom_components.philips_airpurifier.repairs import async_create_issue
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir

from .const import MOCK_STATUS_GEN1

from tests.harness import MockConfigEntry


async def test_setup_entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test successful setup of config entry."""
    assert init_integration.state is ConfigEntryState.LOADED


async def test_setup_entry_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup fails when connection cannot be established."""
    with patch(
        "custom_components.philips_airpurifier.CoAPClient",
    ) as mock_client_cls:
        mock_client_cls.create = AsyncMock(side_effect=TimeoutError)
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_with_a_silent_status_read_waits_for_the_first_push(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test a timed-out first status read loads the entry with unavailable entities until a push."""
    mock_coap_client.get_status.side_effect = TimeoutError
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(er.async_get(hass), mock_config_entry.entry_id)
        if not entry.disabled
    ]
    assert entity_ids
    assert {hass.states.get(entity_id).state for entity_id in entity_ids} == {STATE_UNAVAILABLE}

    async def stream():
        yield MOCK_STATUS_GEN1.copy()

    coordinator = mock_config_entry.runtime_data
    mock_coap_client.observe_status = MagicMock(return_value=stream())
    with patch.object(coordinator, "_async_reconnect", new=AsyncMock()):
        await coordinator._async_observe_status()
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in {hass.states.get(entity_id).state for entity_id in entity_ids}


async def test_unload_entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test unloading a config entry."""
    assert init_integration.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert init_integration.state is ConfigEntryState.NOT_LOADED
    mock_coap_client.shutdown.assert_called()


async def test_setup_entry_without_status_updates_entry(
    hass: HomeAssistant,
) -> None:
    """Test setup stores initial status into config entry when missing."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AC3858/51 Living Room",
        data={
            CONF_HOST: "192.168.1.100",
            CONF_MODEL: "AC3858/51",
            CONF_NAME: "Living Room",
            CONF_DEVICE_ID: "aabbccddeeff",
        },
        unique_id="aabbccddeeff",
    )
    entry.add_to_hass(hass)

    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
        patch.object(hass.config_entries, "async_update_entry") as update_entry,
    ):
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=({"pwr": "1"}, 60))
        client.shutdown = AsyncMock()
        mock_client_cls.create = AsyncMock(return_value=client)

        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    update_entry.assert_called_once()


async def test_async_unload_entry_false_skips_shutdown(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test async_unload_entry does not shutdown when unload_platforms fails."""
    coordinator = init_integration.runtime_data
    coordinator.async_shutdown = AsyncMock()

    with patch.object(hass.config_entries, "async_unload_platforms", new=AsyncMock(return_value=False)):
        result = await async_unload_entry(hass, init_integration)

    assert result is False
    coordinator.async_shutdown.assert_not_called()


async def test_setup_persists_nudge_resting_values_on_change(hass: HomeAssistant) -> None:
    """Push-only models load stored resting values and save them only when they change."""
    status = {"D01S05": "CX7550/01", "D03102": 1, "D03105": 0}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CX7550 Bedroom",
        data={
            CONF_HOST: "192.168.1.100",
            CONF_MODEL: "CX7550",
            CONF_NAME: "Bedroom",
            CONF_DEVICE_ID: "aabbccddeeff",
            CONF_STATUS: status,
            CONF_LAST_NUDGE_VALUES: {"D03105": 0},
        },
        unique_id="aabbccddeeff",
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(status.copy(), client)),
        ) as nudge_fetch,
    ):
        mock_client_cls.create = AsyncMock(return_value=client)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        # The first nudge ended on the persisted value (display stays off).
        assert nudge_fetch.await_args.args[1] == [("D03105", 115), ("D03105", 0)]

        coordinator = entry.runtime_data
        with patch.object(
            hass.config_entries, "async_update_entry", wraps=hass.config_entries.async_update_entry
        ) as update_entry:
            # Unchanged value: nothing is written.
            coordinator._record_nudge_resting_values({**status, "D03105": 0})
            coordinator.async_set_updated_data({**status, "D03105": 0})
            update_entry.assert_not_called()

            # The user turns the display on: the new resting value is saved.
            coordinator._record_nudge_resting_values({**status, "D03105": 115})
            coordinator.async_set_updated_data({**status, "D03105": 115})
            update_entry.assert_called_once()

        assert entry.data[CONF_LAST_NUDGE_VALUES] == {"D03105": 115}
        await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_watchdog_disabled_nudge_uses_persisted_not_cached_status(hass: HomeAssistant) -> None:
    """With the watchdog off, the stale CONF_STATUS seed must not override the persisted value."""
    cached = {"D01S05": "CX7550/01", "D03102": 1, "D03105": 115}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CX7550 Bedroom",
        data={
            CONF_HOST: "192.168.1.100",
            CONF_MODEL: "CX7550",
            CONF_NAME: "Bedroom",
            CONF_DEVICE_ID: "aabbccddeeff",
            CONF_STATUS: cached,
            CONF_LAST_NUDGE_VALUES: {"D03105": 0},
        },
        options={CONF_UPDATE_WATCHDOG: False},
        unique_id="aabbccddeeff",
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=({**cached, "D03105": 0}, client)),
        ) as nudge_fetch,
    ):
        mock_client_cls.create = AsyncMock(return_value=client)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        assert nudge_fetch.await_args.args[1] == [("D03105", 115), ("D03105", 0)]
        await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_without_stored_nudge_values_persists_first_observation(hass: HomeAssistant) -> None:
    """A push-only entry without stored values writes nothing until a push reports one."""
    status = {"D01S05": "CX7550/01", "D03102": 1, "D03105": 115}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="CX7550 Bedroom",
        data={
            CONF_HOST: "192.168.1.100",
            CONF_MODEL: "CX7550",
            CONF_NAME: "Bedroom",
            CONF_DEVICE_ID: "aabbccddeeff",
            CONF_STATUS: status,
        },
        unique_id="aabbccddeeff",
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(status.copy(), client)),
        ),
        patch.object(
            hass.config_entries, "async_update_entry", wraps=hass.config_entries.async_update_entry
        ) as update_entry,
    ):
        mock_client_cls.create = AsyncMock(return_value=client)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        # Nothing observed yet: the empty map matches the absent field, so no write.
        update_entry.assert_not_called()
        assert CONF_LAST_NUDGE_VALUES not in entry.data

        coordinator = entry.runtime_data
        coordinator._record_nudge_resting_values(status)
        coordinator.async_set_updated_data(status)

        update_entry.assert_called_once()
        assert entry.data[CONF_LAST_NUDGE_VALUES] == {"D03105": 115}
        await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_first_refresh_closes_client(hass, mock_config_entry, mock_coap_client):
    """A failed setup must release the CoAP socket before HA retries."""
    mock_config_entry.add_to_hass(hass)

    async def fail_refresh():
        mock_coap_client.shutdown.reset_mock()
        raise RuntimeError("Invalid device response")

    with patch(
        "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator.async_first_refresh_and_observe",
        side_effect=fail_refresh,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_coap_client.shutdown.assert_awaited_once()


async def test_setup_registers_device_metadata(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Register the same metadata with the typed-dict and dataclass DeviceInfo APIs."""
    entry = init_integration
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (DOMAIN, entry.data[CONF_DEVICE_ID]) in device.identifiers
    assert device.manufacturer == "Philips"
    assert device.model == entry.data[CONF_MODEL]
    assert device.name == entry.data[CONF_NAME]


async def test_remove_entry_cleans_up_scoped_repairs(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Remove this entry's repairs without removing another device's repairs."""
    entry_id = init_integration.entry_id
    own_repairs = [f"connectivity_issue_{entry_id}", f"filter_replacement_warning_{entry_id}"]
    for issue_id in own_repairs:
        async_create_issue(hass, issue_id, "test_issue", config_entry_id=entry_id)
    other_issue_id = "filter_replacement_warning_other_entry"
    async_create_issue(hass, other_issue_id, "test_issue")

    await hass.config_entries.async_remove(entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    assert all(registry.async_get_issue(DOMAIN, issue_id) is None for issue_id in own_repairs)
    assert registry.async_get_issue(DOMAIN, other_issue_id) is not None
