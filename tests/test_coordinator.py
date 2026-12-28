"""Tests for Philips AirPurifier coordinator."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch

from aiocoap import Context
from philips_airctrl import CoAPClient
import pytest

from custom_components.philips_airpurifier.const import CONF_STATUS, DEFAULT_MISSED_PACKAGE_COUNT, DOMAIN
from custom_components.philips_airpurifier.coordinator import (
    NUDGE_WATCHDOG_TIMEOUT,
    RECONNECT_INITIAL_DELAY,
    PhilipsAirPurifierCoordinator,
)
from custom_components.philips_airpurifier.model import DeviceInformation
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import MOCK_STATUS_GEN1, TEST_DEVICE_ID, TEST_HOST, TEST_MODEL, TEST_NAME

from tests.harness import MockConfigEntry


async def test_coordinator_data_available(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test coordinator has data after initialization."""
    coordinator = init_integration.runtime_data

    assert coordinator.data is not None
    assert coordinator.data["pwr"] == "1"
    assert coordinator.data["mode"] == "AG"
    assert coordinator.data["DeviceId"] == TEST_DEVICE_ID


async def test_coordinator_properties(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test coordinator properties return correct values."""
    coordinator = init_integration.runtime_data

    assert coordinator.device_id == TEST_DEVICE_ID
    assert coordinator.device_name == TEST_NAME
    assert coordinator.model == TEST_MODEL
    assert coordinator.host == TEST_HOST


async def test_coordinator_device_info(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test coordinator stores correct device info."""
    coordinator = init_integration.runtime_data

    device_info = coordinator.device_info

    # device_info is a DeviceInformation dataclass, not a HA DeviceInfo dict
    assert isinstance(device_info, DeviceInformation)
    assert device_info.model == TEST_MODEL
    assert device_info.name == TEST_NAME
    assert device_info.device_id == TEST_DEVICE_ID
    assert device_info.host == TEST_HOST


async def test_coordinator_set_control_value(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting a single control value."""
    coordinator = init_integration.runtime_data

    await coordinator.async_set_control_value("pwr", "0")

    mock_coap_client.set_control_values.assert_called_once_with(data={"pwr": "0"})


async def test_coordinator_set_control_values(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting multiple control values."""
    coordinator = init_integration.runtime_data

    values = {"pwr": "1", "mode": "M", "om": "s"}
    await coordinator.async_set_control_values(values)

    mock_coap_client.set_control_values.assert_called_once_with(data=values)


async def test_coordinator_set_control_values_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test setting control values raises a translated HomeAssistantError."""
    coordinator = init_integration.runtime_data

    mock_coap_client.set_control_values.side_effect = Exception("connection lost")

    with pytest.raises(HomeAssistantError, match="connection lost") as exc_info:
        await coordinator.async_set_control_values({"pwr": "1"})

    assert exc_info.value.translation_key == "command_failed"
    assert exc_info.value.translation_domain == DOMAIN


async def test_coordinator_async_update_data(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test coordinator update data calls get_status."""
    coordinator = init_integration.runtime_data

    # Reset the mock to clear initialization calls
    mock_coap_client.get_status.reset_mock()

    # Mock updated status
    updated_status = MOCK_STATUS_GEN1.copy()
    updated_status["pm25"] = 25
    mock_coap_client.get_status.return_value = (updated_status, 60)

    # Call internal update method
    result = await coordinator._async_update_data()

    assert result == updated_status
    assert result["pm25"] == 25
    # One-shot reads must not register a CoAP observation (philips-airctrl >= 1.1.0).
    mock_coap_client.get_status.assert_called_once_with(observe=False)


async def test_coordinator_async_update_data_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test coordinator update data raises UpdateFailed on error."""
    coordinator = init_integration.runtime_data

    mock_coap_client.get_status.side_effect = Exception("connection error")

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_coordinator_shutdown(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test coordinator shutdown cancels tasks and shuts down client."""
    coordinator = init_integration.runtime_data

    await coordinator.async_shutdown()

    # Verify client shutdown was called
    mock_coap_client.shutdown.assert_called()

    # Verify tasks are None after shutdown
    assert coordinator._observe_task is None
    assert coordinator._watchdog_task is None
    assert coordinator._reconnect_task is None


async def test_coordinator_model_config(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test coordinator provides model config."""
    coordinator = init_integration.runtime_data

    model_config = coordinator.model_config

    assert model_config is not None
    # DeviceModelConfig has api_generation, not model
    assert model_config.api_generation == "gen1"


async def test_coordinator_client_property(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_coap_client: AsyncMock,
) -> None:
    """Test coordinator client property returns the CoAP client."""
    coordinator = init_integration.runtime_data

    assert coordinator.client == mock_coap_client


async def test_coordinator_mark_available_logs_back_online_once(hass: HomeAssistant) -> None:
    """Test back-online transition logging path."""
    coordinator = _make_coordinator(hass)
    coordinator._device_available = False

    with patch("custom_components.philips_airpurifier.coordinator._LOGGER.info") as info_log:
        coordinator._mark_available()

    assert coordinator._device_available is True
    info_log.assert_called_once()


def _make_coordinator(
    hass: HomeAssistant,
    *,
    model: str = TEST_MODEL,
    client: CoAPClient | AsyncMock | None = None,
    update_watchdog_enabled: bool = True,
    missed_package_count: int = DEFAULT_MISSED_PACKAGE_COUNT,
    stored_status: dict[str, str] | None = None,
) -> PhilipsAirPurifierCoordinator:
    """Create a coordinator instance for unit-path testing."""
    device_info = DeviceInformation(
        model=model,
        name=TEST_NAME,
        device_id=TEST_DEVICE_ID,
        host=TEST_HOST,
    )
    return PhilipsAirPurifierCoordinator(
        hass,
        client or AsyncMock(),
        TEST_HOST,
        device_info,
        update_watchdog_enabled=update_watchdog_enabled,
        missed_package_count_override=missed_package_count,
        config_entry=(
            MockConfigEntry(domain=DOMAIN, data={CONF_STATUS: stored_status}) if stored_status is not None else None
        ),
    )


async def test_coordinator_model_config_family_fallback(hass: HomeAssistant) -> None:
    """Test model family fallback for known model prefixes."""
    coordinator = _make_coordinator(hass, model="AMF765-variant")

    assert coordinator.model_config.api_generation == "gen3"


async def test_coordinator_model_config_default_fallback(hass: HomeAssistant) -> None:
    """Test unknown model falls back to default gen1 config."""
    coordinator = _make_coordinator(hass, model="UNKNOWN_MODEL")

    assert coordinator.model_config.api_generation == "gen1"


async def test_start_observing_cancels_existing_tasks(hass: HomeAssistant) -> None:
    """Test _start_observing cancels old tasks before creating new ones."""
    coordinator = _make_coordinator(hass)
    old_observe = MagicMock()
    old_watchdog = MagicMock()
    coordinator._observe_task = old_observe
    coordinator._watchdog_task = old_watchdog

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task) as create_task:
        coordinator._start_observing()

    old_observe.cancel.assert_called_once()
    old_watchdog.cancel.assert_called_once()
    assert create_task.call_count == 2


async def test_start_observing_without_existing_tasks(hass: HomeAssistant) -> None:
    """Test _start_observing path when no previous tasks exist."""
    coordinator = _make_coordinator(hass)

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task) as create_task:
        coordinator._start_observing()

    assert create_task.call_count == 2


async def test_start_observing_watchdog_disabled(
    hass: HomeAssistant,
) -> None:
    """Test observing starts without watchdog when the option is disabled."""
    coordinator = _make_coordinator(
        hass,
        update_watchdog_enabled=False,
    )

    with patch.object(coordinator, "_async_observe_status", AsyncMock()):
        coordinator._start_observing()

    assert coordinator._observe_task is not None
    assert coordinator._watchdog_task is None

    observe_task = coordinator._observe_task
    observe_task.cancel()
    with suppress(asyncio.CancelledError):
        await observe_task


async def test_async_observe_status_cancelled_raises(hass: HomeAssistant) -> None:
    """Test observe loop propagates cancellation."""
    client = MagicMock()

    async def cancelled_stream():
        raise asyncio.CancelledError
        yield {}

    client.observe_status = MagicMock(return_value=cancelled_stream())
    coordinator = _make_coordinator(hass)
    coordinator.client = client
    coordinator._shutting_down = True

    with pytest.raises(asyncio.CancelledError):
        await coordinator._async_observe_status()


async def test_async_observe_status_error_triggers_reconnect(hass: HomeAssistant) -> None:
    """Test observe loop errors schedule reconnect without marking unavailable."""
    client = MagicMock()

    async def failing_stream():
        msg = "stream failed"
        raise RuntimeError(msg)
        yield {}

    client.observe_status = MagicMock(return_value=failing_stream())
    coordinator = _make_coordinator(hass, client=client)

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with (
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
        patch.object(coordinator, "_mark_unavailable") as mark_unavailable,
        patch.object(hass, "async_create_background_task", side_effect=_fake_create_task) as create_task,
    ):
        await coordinator._async_observe_status()

    reconnect_mock.assert_called_once()
    mark_unavailable.assert_not_called()
    create_task.assert_called_once()


async def test_async_watchdog_triggers_reconnect_when_elapsed(hass: HomeAssistant) -> None:
    """Test watchdog reconnects when updates are overdue."""
    coordinator = _make_coordinator(hass)
    coordinator._timeout = 1
    coordinator._last_update = 1

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=10.0,
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    reconnect_mock.assert_awaited_once()
    # Silence alone is not an outage: the reconnect's sync decides availability.
    assert coordinator.last_update_success


async def test_silent_device_goes_unavailable_when_the_watchdog_reconnect_fails(hass: HomeAssistant) -> None:
    """Test the watchdog leaves availability to the reconnect, which marks a dead device unavailable."""
    coordinator = _make_coordinator(hass)
    coordinator._timeout = 1
    coordinator._last_update = 1

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=10.0,
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(side_effect=TimeoutError),
        ),
        patch.object(coordinator, "_schedule_reconnect_retry"),
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()
        assert coordinator.last_update_success
        await coordinator._reconnect_task

    assert not coordinator.last_update_success


async def test_async_watchdog_no_reconnect_when_recent(hass: HomeAssistant) -> None:
    """Test watchdog does not reconnect when updates are recent."""
    coordinator = _make_coordinator(hass)
    coordinator._timeout = 10
    coordinator._last_update = 100

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=101.0,
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    reconnect_mock.assert_not_awaited()


async def test_async_watchdog_uses_configured_missed_package_count(hass: HomeAssistant) -> None:
    """Test watchdog honors a per-device missed-packet threshold."""
    coordinator = _make_coordinator(hass, missed_package_count=7)
    coordinator._timeout = 10
    coordinator._last_update = 1

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ) as sleep_mock,
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=1 + (10 * 7) + 1,
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    sleep_mock.assert_called_with(70)
    reconnect_mock.assert_awaited_once()


async def test_async_watchdog_uses_longer_interval_for_nudge_devices(hass: HomeAssistant) -> None:
    """Test the watchdog waits NUDGE_WATCHDOG_TIMEOUT, not timeout*count, for nudge devices.

    A nudge device (e.g. CX7550) can legitimately go quiet for a long time
    between real state changes, so it gets a much more patient window than the
    short one used for devices that answer plain reads -- while still catching
    a stream that hangs without ever raising.
    """
    coordinator = _make_coordinator(hass, model="CX7550")
    coordinator._timeout = 1
    coordinator._last_update = 1

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ) as sleep_mock,
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=1 + NUDGE_WATCHDOG_TIMEOUT + 1,
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    sleep_mock.assert_called_with(NUDGE_WATCHDOG_TIMEOUT)
    reconnect_mock.assert_awaited_once()


async def test_async_watchdog_nudge_keeps_availability_on_timeout(hass: HomeAssistant) -> None:
    """Nudge watchdog reconnects without marking entities unavailable."""
    coordinator = _make_coordinator(hass, model="CX7550")
    coordinator._timeout = 1
    coordinator._last_update = 1
    coordinator.last_update_success = True

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ),
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=1 + NUDGE_WATCHDOG_TIMEOUT + 1,
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
        patch.object(coordinator, "_mark_unavailable") as mark_unavailable,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    reconnect_mock.assert_awaited_once()
    mark_unavailable.assert_not_called()
    assert coordinator.last_update_success


async def test_async_reconnect_inflight_guard(hass: HomeAssistant) -> None:
    """Test _async_reconnect returns when reconnect task already running."""
    coordinator = _make_coordinator(hass)
    in_flight = MagicMock()
    in_flight.done.return_value = False
    coordinator._reconnect_task = in_flight

    with patch.object(hass, "async_create_background_task", return_value=MagicMock()) as create_task:
        await coordinator._async_reconnect()

    create_task.assert_not_called()


async def test_do_reconnect_handles_sync_failure(hass: HomeAssistant) -> None:
    """Test a failed sync marks unavailable and schedules exponential retry."""
    old_client = AsyncMock()
    old_client.shutdown = AsyncMock()
    coordinator = _make_coordinator(hass, client=old_client)
    coordinator._reconnect_delay = 5

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(side_effect=TimeoutError),
        ),
        patch.object(coordinator, "_schedule_reconnect_retry") as schedule_retry,
    ):
        await coordinator._do_reconnect()

    schedule_retry.assert_called_once_with(5)
    assert coordinator._reconnect_delay == 10
    assert not coordinator.last_update_success


async def test_do_reconnect_success_resets_backoff(hass: HomeAssistant) -> None:
    """Test successful reconnect resets retry delay and restarts observing."""
    old_client = AsyncMock()
    old_client.shutdown = AsyncMock()
    coordinator = _make_coordinator(hass, client=old_client)
    coordinator._reconnect_delay = 60

    new_client = AsyncMock()
    new_client.get_status.return_value = ({"pwr": "1"}, 30)

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(return_value=new_client),
        ),
        patch.object(coordinator, "_start_observing") as start_observing,
    ):
        await coordinator._do_reconnect()

    start_observing.assert_called_once()
    assert coordinator._reconnect_delay == 5


async def test_async_reconnect_cancels_existing_retry_task(hass: HomeAssistant) -> None:
    """Test reconnect request cancels pending retry timer task."""
    coordinator = _make_coordinator(hass)
    retry_task = MagicMock()
    retry_task.done.return_value = False
    coordinator._reconnect_retry_task = retry_task

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task):
        await coordinator._async_reconnect()

    retry_task.cancel.assert_called_once()
    assert coordinator._reconnect_retry_task is None


async def test_do_reconnect_generic_failure_suppressed(hass: HomeAssistant) -> None:
    """Test reconnect logs and suppresses non-cancelled failures."""
    coordinator = _make_coordinator(hass, client=AsyncMock())

    with patch(
        "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
        new=AsyncMock(side_effect=RuntimeError("connect failed")),
    ):
        await coordinator._do_reconnect()


async def test_do_reconnect_cancelled_propagates(hass: HomeAssistant) -> None:
    """Test reconnect cancellation is propagated."""
    coordinator = _make_coordinator(hass, client=AsyncMock())

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(side_effect=asyncio.CancelledError),
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await coordinator._do_reconnect()


@pytest.mark.parametrize(
    ("error", "stored_status"),
    [
        (RuntimeError("offline"), None),
        (RuntimeError("offline"), {"pwr": "1"}),
        (TimeoutError(), None),
    ],
)
async def test_first_refresh_and_observe_raises_not_ready(
    hass: HomeAssistant, error: Exception, stored_status: dict[str, str] | None
) -> None:
    """Test initial refresh failure raises ConfigEntryNotReady without a usable stored status."""
    client = AsyncMock()
    client.get_status.side_effect = error
    coordinator = _make_coordinator(hass, client=client, stored_status=stored_status)

    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_first_refresh_and_observe()

    assert not coordinator.last_update_success


async def test_first_refresh_timeout_waits_unavailable_for_the_first_push(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a silent first status read seeds the stored status but stays unavailable until a push.

    A sync-only reconnect in between must not present the stored values as live.
    """

    async def stream():
        yield {"pwr": "0"}

    caplog.set_level(logging.INFO)
    client = AsyncMock()
    client.get_status.side_effect = TimeoutError
    coordinator = _make_coordinator(hass, client=client, stored_status={"pwr": "1"})

    with patch.object(coordinator, "_start_observing") as start_observing:
        await coordinator.async_first_refresh_and_observe()

    assert coordinator.data == {"pwr": "1"}
    assert not coordinator.last_update_success
    assert coordinator.connection_diagnostics()["seconds_since_last_push"] is None
    start_observing.assert_called_once()

    replacement = MagicMock()
    replacement.observe_status = MagicMock(return_value=stream())
    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(return_value=replacement),
        ),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()

    assert not coordinator.last_update_success
    assert "waiting for its first push" in caplog.text

    with patch.object(hass, "async_create_background_task", side_effect=_discard_task):
        await coordinator._async_observe_status()

    assert coordinator.data == {"pwr": "0"}
    assert coordinator.last_update_success
    assert coordinator.connection_diagnostics()["seconds_since_last_push"] is not None


async def test_shutdown_suppresses_client_shutdown_exception(hass: HomeAssistant) -> None:
    """Test async_shutdown suppresses client shutdown exceptions."""
    client = AsyncMock()
    client.shutdown.side_effect = RuntimeError("ignore")
    coordinator = _make_coordinator(hass, client=client)

    await coordinator.async_shutdown()


async def test_async_observe_status_success_updates_data(hass: HomeAssistant) -> None:
    """Test observe stream updates coordinator data and timestamp."""

    async def stream():
        yield {"pwr": "1"}

    client = MagicMock()
    client.observe_status = MagicMock(return_value=stream())
    coordinator = _make_coordinator(hass, client=client)

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=123.0,
        ),
        patch.object(hass, "async_create_background_task", side_effect=_fake_create_task),
    ):
        await coordinator._async_observe_status()

    assert coordinator._last_update == 123.0
    assert coordinator.data == {"pwr": "1"}


@pytest.mark.parametrize(
    ("model", "renew_interval"), [("CX5120", 1800), ("CX3550", 1800), ("HU5710", 1800), (None, None)]
)
async def test_async_observe_status_renew_interval(
    hass: HomeAssistant, model: str | None, renew_interval: int | None
) -> None:
    """Push-only models renew the observation only at the nudge watchdog interval."""

    async def stream():
        yield {"D03102": 1}

    client = MagicMock()
    client.observe_status = MagicMock(return_value=stream())
    coordinator = _make_coordinator(hass, client=client, **({"model": model} if model else {}))

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task):
        await coordinator._async_observe_status()

    client.observe_status.assert_called_once_with(renew_interval=renew_interval)


async def test_async_reconnect_creates_task_when_idle(hass: HomeAssistant) -> None:
    """Test reconnect schedules reconnect task when none is running."""
    coordinator = _make_coordinator(hass)

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task) as create_task:
        await coordinator._async_reconnect()

    create_task.assert_called_once()


async def test_async_shutdown_with_none_client(hass: HomeAssistant) -> None:
    """Test shutdown handles missing client gracefully."""
    coordinator = _make_coordinator(hass)
    coordinator.client = None
    coordinator._observe_task = None
    coordinator._watchdog_task = None
    coordinator._reconnect_task = None

    await coordinator.async_shutdown()


async def test_async_watchdog_skips_elapsed_check_when_no_last_update(hass: HomeAssistant) -> None:
    """Test watchdog branch where _last_update is zero."""
    coordinator = _make_coordinator(hass)
    coordinator._timeout = 1
    coordinator._last_update = 0

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=[None, asyncio.CancelledError],
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
    ):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_watchdog()

    reconnect_mock.assert_not_awaited()


async def test_async_reconnect_done_task_creates_new_task(hass: HomeAssistant) -> None:
    """Test reconnect schedules when previous reconnect task is done."""
    coordinator = _make_coordinator(hass)
    done_task = MagicMock()
    done_task.done.return_value = True
    coordinator._reconnect_task = done_task

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task) as create_task:
        await coordinator._async_reconnect()

    create_task.assert_called_once()


async def test_do_reconnect_observes_after_sync_without_a_status_read(hass: HomeAssistant) -> None:
    """Test a completed sync marks the device available and goes straight to observing.

    Push-only firmware answers a status read only when it pushes, so a status
    read here would fail the reconnect of a device that answered the sync.
    """
    old_client = AsyncMock()
    old_client.shutdown = AsyncMock()
    coordinator = _make_coordinator(hass, client=old_client)
    coordinator.async_set_updated_data({"pwr": "1"})
    coordinator._mark_unavailable("watchdog timeout")

    new_client = AsyncMock()

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(return_value=new_client),
        ),
        patch.object(coordinator, "_start_observing") as start_observing,
    ):
        await coordinator._do_reconnect()

    new_client.get_status.assert_not_called()
    assert coordinator.client is new_client
    assert coordinator.data == {"pwr": "1"}
    assert coordinator.last_update_success
    start_observing.assert_called_once()


async def test_async_shutdown_cancels_all_existing_tasks(hass: HomeAssistant) -> None:
    """Test shutdown cancels observe/watchdog/reconnect/retry tasks when present."""
    coordinator = _make_coordinator(hass)

    async def _block_forever():
        await asyncio.Event().wait()

    observe_task = hass.async_create_task(_block_forever())
    watchdog_task = hass.async_create_task(_block_forever())
    reconnect_task = hass.async_create_task(_block_forever())
    reconnect_retry_task = hass.async_create_task(_block_forever())
    coordinator._observe_task = observe_task
    coordinator._watchdog_task = watchdog_task
    coordinator._reconnect_task = reconnect_task
    coordinator._reconnect_retry_task = reconnect_retry_task
    coordinator.client = AsyncMock()

    await coordinator.async_shutdown()

    assert observe_task.cancelled()
    assert watchdog_task.cancelled()
    assert reconnect_task.cancelled()
    assert reconnect_retry_task.cancelled()
    assert coordinator._shutting_down is True
    assert coordinator._observe_task is None
    assert coordinator._watchdog_task is None
    assert coordinator._reconnect_task is None
    assert coordinator._reconnect_retry_task is None


_COORD = "custom_components.philips_airpurifier.coordinator"
_CX_STATUS = {"D01S05": "CX7550/01", "D03102": 1}


@pytest.mark.unit
async def test_first_refresh_via_nudge_success(hass: HomeAssistant) -> None:
    """Test the initial refresh for a nudge-only device publishes status."""
    coordinator = _make_coordinator(hass, model="CX7550")
    handoff_client = AsyncMock()

    with (
        patch(
            f"{_COORD}.async_open_client_with_nudge",
            AsyncMock(return_value=(_CX_STATUS, handoff_client)),
        ),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator.async_first_refresh_and_observe()

    assert coordinator.data == _CX_STATUS
    assert coordinator.client is handoff_client


@pytest.mark.unit
async def test_first_refresh_via_nudge_failure(hass: HomeAssistant) -> None:
    """Test a failing nudge fetch raises ConfigEntryNotReady."""
    coordinator = _make_coordinator(hass, model="CX7550")

    with (
        patch(f"{_COORD}.async_open_client_with_nudge", AsyncMock(side_effect=TimeoutError)),
        patch.object(coordinator, "_start_observing"),
        pytest.raises(ConfigEntryNotReady),
    ):
        await coordinator.async_first_refresh_and_observe()


@pytest.mark.unit
async def test_refresh_via_nudge_handovers_client_without_second_create(hass: HomeAssistant) -> None:
    """After a successful nudge, coordinator.client is the handoff client."""
    coordinator = _make_coordinator(hass, model="CX7550", client=AsyncMock())
    handoff_client = MagicMock()
    previous = coordinator.client

    with (
        patch.object(coordinator, "_async_close_client", new=AsyncMock()) as close_client,
        patch(
            f"{_COORD}.async_open_client_with_nudge",
            AsyncMock(return_value=(_CX_STATUS, handoff_client)),
        ),
        patch(f"{_COORD}.async_create_client", AsyncMock()) as create_client,
    ):
        await coordinator._async_refresh_via_nudge()

    close_client.assert_awaited_once_with(previous)
    create_client.assert_not_awaited()
    assert coordinator.client is handoff_client
    assert coordinator.data == _CX_STATUS


@pytest.mark.unit
async def test_refresh_via_nudge_timeout_does_not_replace_client(hass: HomeAssistant) -> None:
    """A nudge timeout does not assign a new client."""
    stale = AsyncMock()
    coordinator = _make_coordinator(hass, model="CX7550", client=stale)

    with (
        patch.object(coordinator, "_async_close_client", new=AsyncMock()),
        patch(f"{_COORD}.async_open_client_with_nudge", AsyncMock(side_effect=TimeoutError)),
        patch(f"{_COORD}.async_create_client", AsyncMock()) as create_client,
        pytest.raises(TimeoutError),
    ):
        await coordinator._async_refresh_via_nudge()

    create_client.assert_not_awaited()
    assert coordinator.client is stale


@pytest.mark.unit
async def test_reconnect_publishes_acknowledged_nudge_restoration(hass: HomeAssistant) -> None:
    """A reconnect publishes the restored value, even if the first push was transient."""
    coordinator = _make_coordinator(hass, model="CX7550")
    transient = {**_CX_STATUS, "D03105": 0}

    async def observe() -> AsyncIterator[dict[str, str | int]]:
        yield transient

    temporary = MagicMock()
    temporary.observe_status.return_value = observe()
    temporary.set_control_value = AsyncMock(return_value=True)
    temporary.shutdown = AsyncMock()
    previous = coordinator.client

    with (
        patch(f"{_COORD}.CoAPClient.create", AsyncMock(return_value=temporary)),
        patch("custom_components.philips_airpurifier.client._NUDGE_REGISTER_DELAY", 0),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()

    assert coordinator.data == {**_CX_STATUS, "D03105": 115}
    assert coordinator.nudge_resting_values == {}
    assert transient["D03105"] == 0
    assert coordinator.client is temporary
    previous.shutdown.assert_awaited()
    temporary.shutdown.assert_not_awaited()


@pytest.mark.unit
async def test_later_push_updates_the_handed_off_client(hass: HomeAssistant) -> None:
    """A push after the nudge observe ends updates data on the same client.

    The nudge helper's observe generator returns after the first push, which
    cancels that registration. The coordinator has to observe again on the
    handed-off client. A second CoAP client is not created.
    """
    coordinator = _make_coordinator(hass, model="CX7550", update_watchdog_enabled=False)
    later = {**_CX_STATUS, "D03102": 2}
    held = asyncio.Event()
    observations: list[dict[str, int | None]] = []

    async def nudge_push() -> AsyncIterator[dict[str, str | int]]:
        yield {**_CX_STATUS, "D03105": 0}

    async def later_pushes() -> AsyncIterator[dict[str, str | int]]:
        yield later
        await held.wait()

    def observe_status(*_args: object, renew_interval: int | None = None) -> AsyncIterator[dict[str, str | int]]:
        observations.append({"renew_interval": renew_interval})
        if len(observations) == 1:
            return nudge_push()
        return later_pushes()

    client = MagicMock()
    client.observe_status.side_effect = observe_status
    client.set_control_value = AsyncMock(return_value=True)
    client.shutdown = AsyncMock()

    with (
        patch(f"{_COORD}.CoAPClient.create", AsyncMock(return_value=client)) as create_client,
        patch("custom_components.philips_airpurifier.client._NUDGE_REGISTER_DELAY", 0),
    ):
        await coordinator._do_reconnect()
        await hass.async_block_till_done()

    try:
        create_client.assert_awaited_once()
        assert coordinator.client is client
        assert coordinator.data == later
        assert observations == [
            {"renew_interval": None},
            {"renew_interval": NUDGE_WATCHDOG_TIMEOUT},
        ]
        client.shutdown.assert_not_awaited()
    finally:
        held.set()
        await coordinator.async_shutdown()


@pytest.mark.unit
@pytest.mark.parametrize("initial_refresh", [True, False], ids=["setup", "reconnect"])
async def test_stalled_nudge_writes_fail_setup_or_back_off_reconnect(
    hass: HomeAssistant, initial_refresh: bool
) -> None:
    """An unreachable push-only device leaves setup or reconnect within the nudge deadline."""
    coordinator = _make_coordinator(hass, model="CX7550")
    never = asyncio.Event()

    async def observe() -> AsyncIterator[dict[str, int]]:
        await never.wait()
        yield {"D03105": 0}

    async def write(_key: str, _value: int) -> None:
        await never.wait()

    temporary = MagicMock()
    temporary.observe_status.return_value = observe()
    temporary.set_control_value = AsyncMock(side_effect=write)
    temporary.shutdown = AsyncMock()
    client_module = "custom_components.philips_airpurifier.client"

    with (
        patch(f"{_COORD}.CoAPClient.create", AsyncMock(return_value=temporary)) as create,
        patch(f"{client_module}._NUDGE_REGISTER_DELAY", 0),
        patch(f"{client_module}._NUDGE_WRITE_TIMEOUT", 0.01),
        patch(f"{client_module}._NUDGE_WAIT_TIMEOUT", 0.01),
        patch.object(coordinator, "_schedule_reconnect_retry") as retry,
        patch.object(coordinator, "_start_observing") as start,
    ):
        if initial_refresh:
            with pytest.raises(ConfigEntryNotReady) as error:
                await asyncio.wait_for(coordinator.async_first_refresh_and_observe(), timeout=1)
            assert isinstance(error.value.__cause__, TimeoutError)
            retry.assert_not_called()
        else:
            await asyncio.wait_for(coordinator._do_reconnect(), timeout=1)
            retry.assert_called_once_with(RECONNECT_INITIAL_DELAY)
            assert coordinator._reconnect_delay == RECONNECT_INITIAL_DELAY * 2
            assert not coordinator.last_update_success

    start.assert_not_called()
    create.assert_awaited_once()
    temporary.shutdown.assert_awaited_once()


@pytest.mark.unit
async def test_update_data_nudge_returns_cached(hass: HomeAssistant) -> None:
    """Test polling a nudge-only device returns the last pushed status."""
    coordinator = _make_coordinator(hass, model="CX7550")
    coordinator.async_set_updated_data(_CX_STATUS)

    result = await coordinator._async_update_data()

    assert result == _CX_STATUS


@pytest.mark.unit
async def test_update_data_nudge_fetches_when_empty(hass: HomeAssistant) -> None:
    """Test polling a nudge-only device with no data triggers a nudge fetch."""
    coordinator = _make_coordinator(hass, model="CX7550")

    with patch(f"{_COORD}.async_fetch_status_with_nudge", AsyncMock(return_value=_CX_STATUS)):
        result = await coordinator._async_update_data()

    assert result == _CX_STATUS


@pytest.mark.unit
async def test_update_data_nudge_failure_raises(hass: HomeAssistant) -> None:
    """Test a failing nudge fetch during polling raises UpdateFailed."""
    coordinator = _make_coordinator(hass, model="CX7550")

    with (
        patch(f"{_COORD}.async_fetch_status_with_nudge", AsyncMock(side_effect=Exception)),
        pytest.raises(UpdateFailed),
    ):
        await coordinator._async_update_data()


@pytest.mark.unit
async def test_start_observing_nudge_still_runs_watchdog(hass: HomeAssistant) -> None:
    """Test nudge-only devices still get a (longer) watchdog timer.

    A hung observe stream (socket alive, no data, no exception) never raises,
    so `_async_observe_status` never reconnects on its own; only the watchdog
    catches that. It's skipped only when the user has explicitly disabled it.
    """
    coordinator = _make_coordinator(hass, model="CX7550")

    with patch.object(coordinator, "_async_observe_status", AsyncMock()):
        coordinator._start_observing()

    assert coordinator._observe_task is not None
    assert coordinator._watchdog_task is not None

    for task in (coordinator._observe_task, coordinator._watchdog_task):
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_start_observing_watchdog_disabled_skips_nudge_watchdog(hass: HomeAssistant) -> None:
    """Test the per-device watchdog toggle still disables it for nudge devices."""
    coordinator = _make_coordinator(hass, model="CX7550", update_watchdog_enabled=False)

    with patch.object(coordinator, "_async_observe_status", AsyncMock()):
        coordinator._start_observing()

    assert coordinator._observe_task is not None
    assert coordinator._watchdog_task is None

    observe_task = coordinator._observe_task
    observe_task.cancel()
    with suppress(asyncio.CancelledError):
        await observe_task


@pytest.mark.unit
def test_build_status_nudge_defaults_without_data(hass: HomeAssistant) -> None:
    """With no observed data the nudge uses the model's transient/resting pair."""
    coordinator = _make_coordinator(hass, model="CX7550")

    assert coordinator._build_status_nudge() == [("D03105", 0), ("D03105", 115)]


@pytest.mark.unit
def test_build_status_nudge_restores_display_off(hass: HomeAssistant) -> None:
    """When the user left the display off, the nudge ends on off (0)."""
    coordinator = _make_coordinator(hass, model="CX7550")
    coordinator.async_set_updated_data({**_CX_STATUS, "D03105": 0})

    # Goes through a different transient value (115) and returns to 0.
    assert coordinator._build_status_nudge() == [("D03105", 115), ("D03105", 0)]


@pytest.mark.unit
@pytest.mark.parametrize(("model", "brightness"), [("CX7550", 123), ("CX5120", 47), ("CX3550", 64)])
def test_build_status_nudge_restores_custom_brightness(hass: HomeAssistant, model: str, brightness: int) -> None:
    """The nudge ends on whatever backlight value was last observed."""
    coordinator = _make_coordinator(hass, model=model)
    coordinator.async_set_updated_data({"D03105": brightness})

    assert coordinator._build_status_nudge() == [("D03105", 0), ("D03105", brightness)]


@pytest.mark.unit
def test_build_status_nudge_empty_without_config(hass: HomeAssistant) -> None:
    """A model without a status_nudge yields an empty sequence."""
    coordinator = _make_coordinator(hass)

    assert coordinator._build_status_nudge() == []


@pytest.mark.unit
@pytest.mark.parametrize("model", ["HU1509", "HU1510", "HU4209/00"])
def test_build_status_nudge_hu1509_family(hass: HomeAssistant, model: str) -> None:
    """HU1509/HU1510/HU4209 share the same push-only display-backlight nudge.

    The model declares the suffixed NEW2_DISPLAY_BACKLIGHT4 key ("D03105#2")
    to pick its value scheme, but the nudge must use the bare wire key
    ("D03105") -- that's what the pushed status and every other write path
    use -- otherwise the last-known-value restore below never matches.
    """
    coordinator = _make_coordinator(hass, model=model)

    assert coordinator._build_status_nudge() == [("D03105", 0), ("D03105", 115)]


@pytest.mark.unit
@pytest.mark.parametrize("model", ["CX5120", "CX3550"])
def test_build_status_nudge_cx_backlight(hass: HomeAssistant, model: str) -> None:
    """CX5120 and CX3550 are push-only: the nudge toggles the display backlight (D03105, 0/100)."""
    coordinator = _make_coordinator(hass, model=model)

    assert coordinator._build_status_nudge() == [("D03105", 0), ("D03105", 100)]


@pytest.mark.unit
@pytest.mark.parametrize("model", ["CX5120", "CX3550"])
def test_build_status_nudge_cx_backlight_restores_display_off(hass: HomeAssistant, model: str) -> None:
    """When the display was left off, the nudge ends on off (0)."""
    coordinator = _make_coordinator(hass, model=model)
    coordinator.async_set_updated_data({"D03105": 0})

    assert coordinator._build_status_nudge() == [("D03105", 100), ("D03105", 0)]


@pytest.mark.unit
def test_build_status_nudge_hu1509_restores_last_known_value(hass: HomeAssistant) -> None:
    """The suffix must be stripped before the last-known-value lookup, or it never matches."""
    coordinator = _make_coordinator(hass, model="HU1509")
    coordinator.async_set_updated_data({"D03105": 0})

    assert coordinator._build_status_nudge() == [("D03105", 115), ("D03105", 0)]


@pytest.mark.unit
def test_build_status_nudge_hu5710(hass: HomeAssistant) -> None:
    """HU5710 is push-only: the nudge toggles the beep setting (D03130), not the display."""
    coordinator = _make_coordinator(hass, model="HU5710")

    assert coordinator._build_status_nudge() == [("D03130", 0), ("D03130", 100)]


@pytest.mark.unit
@pytest.mark.parametrize("beep", [0, 1, 100])
def test_build_status_nudge_hu5710_restores_beep(hass: HomeAssistant, beep: int) -> None:
    """The nudge ends on the reported beep value; firmware 0.4.7 reports 1 when it turned the beep on itself."""
    coordinator = _make_coordinator(hass, model="HU5710")
    coordinator.async_set_updated_data({"D03130": beep})

    transient, resting = coordinator._build_status_nudge()

    assert resting == ("D03130", beep)
    assert transient == ("D03130", 0 if beep else 100)


@pytest.mark.unit
async def test_do_reconnect_nudge(hass: HomeAssistant) -> None:
    """Test reconnect for a nudge-only device re-fetches via nudge."""
    coordinator = _make_coordinator(hass, model="CX7550", client=AsyncMock())
    handoff_client = AsyncMock()

    with (
        patch(
            f"{_COORD}.async_open_client_with_nudge",
            AsyncMock(return_value=(_CX_STATUS, handoff_client)),
        ),
        patch(f"{_COORD}.async_create_client", AsyncMock()) as create_client,
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()

    create_client.assert_not_awaited()
    assert coordinator.client is handoff_client
    assert coordinator.data == _CX_STATUS


async def test_do_reconnect_nudge_defers_unavailable_on_first_failure(hass: HomeAssistant) -> None:
    """A single failed nudge reconnect keeps cached status visible."""
    coordinator = _make_coordinator(hass, model="CX7550", client=AsyncMock())
    coordinator.async_set_updated_data(_CX_STATUS)
    coordinator.last_update_success = True

    with (
        patch.object(coordinator, "_async_stop_observer", new=AsyncMock()),
        patch.object(coordinator, "_async_refresh_via_nudge", side_effect=TimeoutError()),
        patch.object(coordinator, "_schedule_reconnect_retry") as retry,
        patch.object(coordinator, "_mark_unavailable") as mark_unavailable,
    ):
        await coordinator._do_reconnect()

    mark_unavailable.assert_not_called()
    assert coordinator.last_update_success
    assert coordinator._consecutive_reconnect_failures == 1
    retry.assert_called_once()


async def test_do_reconnect_nudge_marks_unavailable_after_second_failure(hass: HomeAssistant) -> None:
    """Two nudge reconnect failures in a row still mark the device unavailable."""
    coordinator = _make_coordinator(hass, model="CX7550", client=AsyncMock())
    coordinator.async_set_updated_data(_CX_STATUS)
    coordinator._consecutive_reconnect_failures = 1

    with (
        patch.object(coordinator, "_async_stop_observer", new=AsyncMock()),
        patch.object(coordinator, "_async_refresh_via_nudge", side_effect=TimeoutError()),
        patch.object(coordinator, "_schedule_reconnect_retry"),
        patch.object(coordinator, "_mark_unavailable") as mark_unavailable,
    ):
        await coordinator._do_reconnect()

    mark_unavailable.assert_called_once_with("reconnect failed")


async def test_do_reconnect_survives_a_hanging_shutdown(hass: HomeAssistant) -> None:
    """Test a client whose shutdown() never returns does not block the reconnect.

    That call runs before anything else in `_do_reconnect`, so an unbounded one
    stalls the reconnect before it has even tried to reach the device.
    """

    async def _never_shutdown():
        await asyncio.sleep(3600)

    stuck_client = MagicMock()
    stuck_client.shutdown = _never_shutdown
    coordinator = _make_coordinator(hass, client=stuck_client)

    fresh_client = AsyncMock()
    fresh_client.get_status = AsyncMock(return_value=(MOCK_STATUS_GEN1, 60))

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.async_create_client",
            new=AsyncMock(return_value=fresh_client),
        ),
        patch("custom_components.philips_airpurifier.coordinator.SHUTDOWN_TIMEOUT", 0.05),
        patch.object(coordinator, "_schedule_reconnect_retry") as retry,
        patch.object(coordinator, "_start_observing") as start_observing,
    ):
        await asyncio.wait_for(coordinator._do_reconnect(), timeout=5)

    start_observing.assert_called_once()
    retry.assert_not_called()


async def test_async_reconnect_cancels_a_wedged_reconnect(hass: HomeAssistant) -> None:
    """Test a reconnect older than the ceiling is cancelled rather than deferred to."""
    coordinator = _make_coordinator(hass)

    async def _wedged():
        await asyncio.sleep(3600)

    wedged_task = asyncio.create_task(_wedged())
    coordinator._reconnect_task = wedged_task
    coordinator._reconnect_started = time.monotonic() - 10_000

    def _close_and_mock(coro, *_args, **_kwargs):
        # Close the coroutine we are not running, or pytest reports it as never
        # awaited. Same approach as test_async_observe_status_error_triggers_reconnect.
        coro.close()
        return MagicMock()

    try:
        with (
            patch("custom_components.philips_airpurifier.coordinator.RECONNECT_TASK_MAX", 1),
            patch.object(hass, "async_create_background_task", side_effect=_close_and_mock) as create_task,
        ):
            await coordinator._async_reconnect()

        create_task.assert_called_once()
        assert wedged_task.cancelled() or wedged_task.cancelling()
    finally:
        wedged_task.cancel()
        with suppress(asyncio.CancelledError):
            await wedged_task


async def test_async_reconnect_leaves_a_young_reconnect_alone(hass: HomeAssistant) -> None:
    """Test the duplicate guard still holds for a reconnect that has just started.

    The ceiling must not turn into "always replace": a reconnect in progress is
    the case the guard exists for.
    """
    coordinator = _make_coordinator(hass)

    async def _running():
        await asyncio.sleep(3600)

    young_task = asyncio.create_task(_running())
    coordinator._reconnect_task = young_task
    coordinator._reconnect_started = time.monotonic()

    try:
        with patch.object(hass, "async_create_background_task") as create_task:
            await coordinator._async_reconnect()

        create_task.assert_not_called()
        assert not young_task.cancelled()
    finally:
        young_task.cancel()
        with suppress(asyncio.CancelledError):
            await young_task


def test_missed_package_count_fallbacks(hass: HomeAssistant) -> None:
    """Test coordinator missed_package_count property with and without overrides."""
    device_info = DeviceInformation(name="Purifier", model="AC3858/50", device_id="id123", host="1.2.3.4")
    client = MagicMock()
    coord1 = PhilipsAirPurifierCoordinator(hass, client, "1.2.3.4", device_info, missed_package_count=9)
    assert coord1.missed_package_count == 9

    coord2 = PhilipsAirPurifierCoordinator(hass, client, "1.2.3.4", device_info)
    assert coord2.missed_package_count == coord2.model_config.missed_package_count


async def test_schedule_reconnect_retry_lifecycle(hass: HomeAssistant) -> None:
    """Test _schedule_reconnect_retry shutdown check, task replacement, and execution."""
    coordinator = _make_coordinator(hass)

    coordinator._shutting_down = True
    coordinator._schedule_reconnect_retry(10)
    assert coordinator._reconnect_retry_task is None

    coordinator._shutting_down = False
    prior_task = MagicMock()
    prior_task.done.return_value = False
    coordinator._reconnect_retry_task = prior_task

    with patch.object(coordinator, "_async_retry_reconnect", AsyncMock()):
        coordinator._schedule_reconnect_retry(10)
        prior_task.cancel.assert_called_once()
        assert coordinator._reconnect_retry_task is not None

    with (
        patch("asyncio.sleep", AsyncMock()),
        patch.object(coordinator, "_async_reconnect", AsyncMock()) as mock_reconnect,
    ):
        await coordinator._async_retry_reconnect(5)
        mock_reconnect.assert_awaited_once()


@pytest.mark.unit
def test_build_status_nudge_uses_persisted_value_without_data(hass: HomeAssistant) -> None:
    """After a restart the nudge ends on the persisted resting value, not the default."""
    coordinator = PhilipsAirPurifierCoordinator(
        hass,
        AsyncMock(),
        TEST_HOST,
        DeviceInformation(model="CX7550", name=TEST_NAME, device_id=TEST_DEVICE_ID, host=TEST_HOST),
        last_nudge_values={"D03105": 0},
    )

    assert coordinator._build_status_nudge() == [("D03105", 115), ("D03105", 0)]


@pytest.mark.unit
def test_build_status_nudge_observed_value_beats_cached_status(hass: HomeAssistant) -> None:
    """A cached/seeded status can't override the value the observe stream reported."""
    coordinator = PhilipsAirPurifierCoordinator(
        hass,
        AsyncMock(),
        TEST_HOST,
        DeviceInformation(model="CX7550", name=TEST_NAME, device_id=TEST_DEVICE_ID, host=TEST_HOST),
        last_nudge_values={"D03105": 0},
    )
    coordinator.async_set_updated_data({**_CX_STATUS, "D03105": 123})

    assert coordinator._build_status_nudge() == [("D03105", 115), ("D03105", 0)]


@pytest.mark.unit
def test_build_status_nudge_new_observation_replaces_persisted_value(hass: HomeAssistant) -> None:
    """A fresh push from the device replaces the value persisted from an earlier run."""
    coordinator = PhilipsAirPurifierCoordinator(
        hass,
        AsyncMock(),
        TEST_HOST,
        DeviceInformation(model="CX7550", name=TEST_NAME, device_id=TEST_DEVICE_ID, host=TEST_HOST),
        last_nudge_values={"D03105": 0},
    )
    coordinator._record_nudge_resting_values({**_CX_STATUS, "D03105": 123})

    assert coordinator._build_status_nudge() == [("D03105", 0), ("D03105", 123)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("persisted", "expected"),
    [
        ({"D03105": 0, "D03102": 1, "D0312D": None}, {"D03105": 0}),
        ({"D03105": None}, {}),
        (["D03105", 0], {}),
        (None, {}),
    ],
)
def test_persisted_nudge_values_are_filtered(hass: HomeAssistant, persisted: object, expected: dict) -> None:
    """Only non-None values of the model's own nudge keys are kept."""
    coordinator = PhilipsAirPurifierCoordinator(
        hass,
        AsyncMock(),
        TEST_HOST,
        DeviceInformation(model="CX7550", name=TEST_NAME, device_id=TEST_DEVICE_ID, host=TEST_HOST),
        last_nudge_values=persisted,  # type: ignore[arg-type]
    )

    assert coordinator.nudge_resting_values == expected


@pytest.mark.unit
async def test_observe_stream_records_nudge_resting_values(hass: HomeAssistant) -> None:
    """Ordinary pushes update the resting values; pushes without the key keep them."""

    async def stream():
        yield {**_CX_STATUS, "D03105": 0}
        yield {"D03102": 0}

    client = MagicMock()
    client.observe_status = MagicMock(return_value=stream())
    coordinator = _make_coordinator(hass, model="CX7550", client=client)

    def _fake_create_task(coro, *_args, **_kwargs):
        coro.close()
        return MagicMock()

    with patch.object(hass, "async_create_background_task", side_effect=_fake_create_task):
        await coordinator._async_observe_status()

    assert coordinator.nudge_resting_values == {"D03105": 0}


@pytest.mark.unit
def test_nudge_snapshot_does_not_record_resting_value(hass: HomeAssistant) -> None:
    """A status published outside the observe stream (e.g. a nudge snapshot) is ignored."""
    coordinator = _make_coordinator(hass, model="CX7550")
    coordinator.async_set_updated_data({**_CX_STATUS, "D03105": 115})

    assert coordinator.nudge_resting_values == {}


async def test_first_refresh_uses_cache_with_watchdog_disabled(hass: HomeAssistant) -> None:
    """Cached startup does not open a second CoAP status request."""
    coordinator = _make_coordinator(hass, update_watchdog_enabled=False)
    coordinator.async_set_updated_data({"pwr": "1"})
    with patch.object(coordinator, "_start_observing") as observe:
        await coordinator.async_first_refresh_and_observe()
    observe.assert_called_once()
    coordinator.client.get_status.assert_not_called()
    assert coordinator.data == {"pwr": "1"}
    assert coordinator.last_update_success


async def test_shutdown_is_idempotent(hass: HomeAssistant) -> None:
    """HA unloading and setup cleanup may both request shutdown."""
    coordinator = _make_coordinator(hass)
    await coordinator.async_shutdown()
    await coordinator.async_shutdown()
    coordinator.client.shutdown.assert_awaited_once()


async def test_concurrent_shutdown_waits_and_closes_once(hass: HomeAssistant) -> None:
    """Concurrent lifecycle callbacks share one bounded cleanup."""
    coordinator = _make_coordinator(hass)
    await asyncio.gather(coordinator.async_shutdown(), coordinator.async_shutdown())
    coordinator.client.shutdown.assert_awaited_once()
    assert coordinator._shutdown_complete
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_control_value("pwr", "1")
    coordinator.client.set_control_values.assert_not_called()


async def test_no_observation_or_reconnect_after_shutdown(hass: HomeAssistant) -> None:
    """A late observation dispatch cannot revive an unloaded device."""
    coordinator = _make_coordinator(hass)
    await coordinator.async_shutdown()
    with patch.object(hass, "async_create_background_task") as create:
        coordinator._start_observing()
        await coordinator._async_reconnect()
    create.assert_not_called()


async def test_intentionally_cancelled_observation_does_not_reconnect(hass: HomeAssistant) -> None:
    """Replacing an observation must not race a reconnect of its own."""
    coordinator = _make_coordinator(hass)

    async def cancelled_stream():
        raise asyncio.CancelledError
        yield {}

    coordinator.client.observe_status = MagicMock(return_value=cancelled_stream())
    with patch.object(hass, "async_create_background_task") as create:
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_observe_status()
    create.assert_not_called()


async def test_shutdown_closes_client_with_cancellation_resistant_task(hass: HomeAssistant) -> None:
    """Device socket cleanup cannot wait forever for an observation task."""
    coordinator = _make_coordinator(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    async def resistant():
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    task = hass.async_create_background_task(resistant(), "test_resistant_observation")
    await started.wait()
    coordinator._observe_task = task
    with patch("custom_components.philips_airpurifier.coordinator.SHUTDOWN_TIMEOUT", 0.01):
        await coordinator.async_shutdown()
    coordinator.client.shutdown.assert_awaited_once()
    release.set()
    await task


@pytest.mark.parametrize("model", [TEST_MODEL, "CX7550"])
async def test_replacement_client_closed_when_shutdown_wins(hass: HomeAssistant, model: str) -> None:
    """A late client connection is closed without reactivating observation."""
    coordinator = _make_coordinator(hass, model=model)
    replacement = AsyncMock()

    if model == "CX7550":

        async def open_nudge(*_args, **_kwargs):
            coordinator._shutting_down = True
            return (_CX_STATUS, replacement)

        patch_target = f"{_COORD}.async_open_client_with_nudge"
        patch_factory = patch(patch_target, side_effect=open_nudge)
    else:

        async def create(*_args, **_kwargs):
            coordinator._shutting_down = True
            return replacement

        patch_factory = patch(f"{_COORD}.async_create_client", side_effect=create)

    with (
        patch_factory,
        patch.object(coordinator, "_async_nudge_fetch", return_value={"pwr": "1"}),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()
    replacement.shutdown.assert_awaited_once()
    assert coordinator.client is not replacement


# Issue #172: lifecycle logging, push accounting and lifecycle hygiene.


def _discard_task(coro, *_args, **_kwargs):
    coro.close()
    return MagicMock()


async def test_reconnect_failure_reports_stage_and_type(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed reconnect logs which stage failed and the exception type."""
    coordinator = _make_coordinator(hass, client=AsyncMock())

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(side_effect=TimeoutError),
        ),
        patch.object(coordinator, "_schedule_reconnect_retry"),
    ):
        await coordinator._do_reconnect()

    assert "failed at the create stage (TimeoutError" in caplog.text
    assert coordinator.connection_diagnostics()["last_reconnect_error"] == {"stage": "create", "type": "TimeoutError"}
    assert coordinator._consecutive_reconnect_failures == 1


async def test_reconnect_success_logs_attempts_and_outage(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A successful reconnect reports the attempt count and outage duration."""
    caplog.set_level(logging.INFO)
    coordinator = _make_coordinator(hass, client=AsyncMock())
    new_client = AsyncMock()
    new_client.get_status.return_value = ({"pwr": "1"}, 30)
    coordinator._mark_unavailable("watchdog timeout")
    coordinator._outage_started -= 125
    coordinator._reconnect_attempts = 2
    coordinator._consecutive_reconnect_failures = 2

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(return_value=new_client),
        ),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()

    assert "after 3 attempt(s), unavailable for 125 seconds" in caplog.text
    assert coordinator._reconnect_attempts == 0
    assert coordinator._consecutive_reconnect_failures == 0
    assert coordinator.connection_diagnostics()["outage_seconds"] is None


async def test_reconnect_success_without_outage_logs_attempts(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A reconnect after a stream ending, with the device still available, logs no duration."""
    caplog.set_level(logging.INFO)
    coordinator = _make_coordinator(hass, model="CX7550", client=AsyncMock())

    with (
        patch.object(coordinator, "_async_refresh_via_nudge", new=AsyncMock()),
        patch.object(coordinator, "_start_observing"),
    ):
        await coordinator._do_reconnect()

    assert "Reconnected to" in caplog.text
    assert "unavailable for" not in caplog.text


async def test_reconnect_stops_old_observer_before_client_shutdown(hass: HomeAssistant) -> None:
    """The reconnect entry retires the old observer before closing its client."""
    order: list[str] = []
    client = AsyncMock()
    client.shutdown.side_effect = lambda: order.append("client_shutdown")
    coordinator = _make_coordinator(hass, client=client)

    async def stop_observer() -> None:
        order.append("stop_observer")

    with (
        patch.object(coordinator, "_async_stop_observer", side_effect=stop_observer),
        patch(
            "custom_components.philips_airpurifier.coordinator.CoAPClient.create",
            new=AsyncMock(side_effect=RuntimeError("connect failed")),
        ),
        patch.object(coordinator, "_schedule_reconnect_retry"),
    ):
        await coordinator._do_reconnect()

    assert order == ["stop_observer", "client_shutdown"]


async def test_stop_observer_cancels_and_awaits_running_task(hass: HomeAssistant) -> None:
    """Stopping a running observer cancels it, waits for it and bumps the generation."""
    coordinator = _make_coordinator(hass)
    started = asyncio.Event()

    async def run_forever() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(run_forever())
    await started.wait()
    coordinator._observe_task = task

    await coordinator._async_stop_observer()

    assert task.cancelled()
    assert coordinator._observe_task is None
    assert coordinator._observe_generation == 1


async def test_stop_observer_handles_missing_and_finished_tasks(hass: HomeAssistant) -> None:
    """Stopping is a no-op apart from the generation when no observer is running."""
    coordinator = _make_coordinator(hass)
    await coordinator._async_stop_observer()

    async def fail() -> None:
        raise RuntimeError("stream failed")

    finished = asyncio.create_task(fail())
    with suppress(RuntimeError):
        await finished
    coordinator._observe_task = finished
    await coordinator._async_stop_observer()

    assert coordinator._observe_generation == 2


async def test_stop_observer_retrieves_error_of_task_that_finishes_while_waiting(hass: HomeAssistant) -> None:
    """An observer that ends with an error during the wait has its error retrieved."""
    coordinator = _make_coordinator(hass)

    async def fail_on_cancel() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise RuntimeError("closed") from None

    task = asyncio.create_task(fail_on_cancel())
    await asyncio.sleep(0)
    coordinator._observe_task = task

    await coordinator._async_stop_observer()

    assert isinstance(task.exception(), RuntimeError)


async def test_start_observing_starts_a_new_session(hass: HomeAssistant) -> None:
    """Each observation session gets a new generation and fresh push counters."""
    coordinator = _make_coordinator(hass)
    coordinator._session_pushes = 4
    coordinator._session_first_push = 1.0

    with patch.object(hass, "async_create_background_task", side_effect=_discard_task):
        coordinator._start_observing()

    assert coordinator._observe_generation == 1
    assert coordinator._session_pushes == 0
    assert coordinator._session_first_push is None


async def test_observe_counts_pushes_and_records_first_push(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Each pushed status is counted and the first push latency is logged."""
    caplog.set_level(logging.DEBUG)
    client = MagicMock()

    async def stream():
        yield {"pwr": "1"}
        yield {"pwr": "0"}

    client.observe_status = MagicMock(return_value=stream())
    coordinator = _make_coordinator(hass, client=client)
    coordinator._observe_generation = 3

    with patch.object(hass, "async_create_background_task", side_effect=_discard_task) as create_task:
        await coordinator._async_observe_status(3)

    assert coordinator._session_pushes == 2
    assert coordinator._session_first_push is not None
    assert "First observation push" in caplog.text
    assert "ended without an error" in caplog.text
    # A normally ending stream of the current session still requests recovery.
    create_task.assert_called_once()
    snapshot = coordinator.connection_diagnostics()
    assert snapshot["session_pushes"] == 2
    assert snapshot["first_push_latency"] is not None


async def test_stale_observer_does_not_reconnect_or_count(hass: HomeAssistant) -> None:
    """An observer replaced by a newer session neither counts pushes nor reconnects."""
    client = MagicMock()

    async def stream():
        yield {"pwr": "1"}
        raise RuntimeError("old stream closed")

    client.observe_status = MagicMock(return_value=stream())
    coordinator = _make_coordinator(hass, client=client)
    coordinator._observe_generation = 5

    with patch.object(hass, "async_create_background_task", side_effect=_discard_task) as create_task:
        await coordinator._async_observe_status(4)

    create_task.assert_not_called()
    assert coordinator._session_pushes == 0


async def test_first_push_check_logs_only_for_a_silent_current_session(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The no-initial-response message fires only for the current, silent session."""
    caplog.set_level(logging.INFO)
    coordinator = _make_coordinator(hass)
    coordinator._observe_generation = 2

    coordinator._check_first_push(1)
    assert "no initial response" not in caplog.text

    coordinator._session_pushes = 1
    coordinator._check_first_push(2)
    assert "no initial response" not in caplog.text

    coordinator._session_pushes = 0
    coordinator._check_first_push(2)
    assert caplog.text.count("no initial response") == 1


async def test_first_push_check_is_cancelled_when_the_session_ends(hass: HomeAssistant) -> None:
    """The first-push timer never outlives its observation session."""
    client = MagicMock()
    handles: list[asyncio.TimerHandle] = []
    loop = asyncio.get_running_loop()
    real_call_later = loop.call_later

    def record_call_later(*args, **kwargs):
        handle = real_call_later(*args, **kwargs)
        handles.append(handle)
        return handle

    async def silent_stream():
        raise RuntimeError("closed before any push")
        yield {}

    client.observe_status = MagicMock(return_value=silent_stream())
    coordinator = _make_coordinator(hass, client=client)

    with (
        patch.object(loop, "call_later", side_effect=record_call_later),
        patch.object(hass, "async_create_background_task", side_effect=_discard_task),
    ):
        await coordinator._async_observe_status()

    assert len(handles) == 1
    assert handles[0].cancelled()


async def test_watchdog_sleeps_until_the_window_after_the_last_push(hass: HomeAssistant) -> None:
    """The watchdog wakes about one interval after the last push, not on a fixed tick."""
    coordinator = _make_coordinator(hass, missed_package_count=10)
    coordinator._timeout = 60
    coordinator._last_update = 1000

    with (
        patch(
            "custom_components.philips_airpurifier.coordinator.asyncio.sleep",
            side_effect=asyncio.CancelledError,
        ) as sleep_mock,
        # 200 s after the last push, 400 s of the 600 s window remain.
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            return_value=1200.0,
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await coordinator._async_watchdog()

    sleep_mock.assert_called_once_with(400)


async def test_watchdog_expires_one_interval_after_the_last_push(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Expiry is detected at about I after the last push and reports the session pushes."""
    coordinator = _make_coordinator(hass, missed_package_count=10)
    coordinator._timeout = 60
    coordinator._last_update = 1000
    coordinator._session_pushes = 7

    clock = {"now": 1200.0}
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) == 3:
            raise asyncio.CancelledError
        clock["now"] += delay

    with (
        patch("custom_components.philips_airpurifier.coordinator.asyncio.sleep", side_effect=fake_sleep),
        patch(
            "custom_components.philips_airpurifier.coordinator.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch.object(coordinator, "_async_reconnect", new=AsyncMock()) as reconnect_mock,
        patch.object(coordinator, "_mark_unavailable") as mark_unavailable,
        pytest.raises(asyncio.CancelledError),
    ):
        await coordinator._async_watchdog()

    # 400 s to the deadline, then the minimum sleep past the strict ">" check,
    # then a full interval before re-checking after the reconnect request.
    assert sleeps == [400, 1, 600]
    reconnect_mock.assert_awaited_once()
    mark_unavailable.assert_not_called()
    assert "No updates from" in caplog.text
    assert "watchdog interval 600 seconds, 7 push(es)" in caplog.text


async def test_connection_diagnostics_reports_reconnect_in_progress(hass: HomeAssistant) -> None:
    """The lifecycle snapshot reports an active reconnect and its age."""
    coordinator = _make_coordinator(hass)
    reconnect = MagicMock()
    reconnect.done.return_value = False
    coordinator._reconnect_task = reconnect
    coordinator._reconnect_started = time.monotonic() - 12

    snapshot = coordinator.connection_diagnostics()

    assert snapshot["reconnect_in_progress"] is True
    assert snapshot["reconnect_age"] >= 12
    assert snapshot["observer_running"] is False
    assert snapshot["seconds_since_last_update"] is None
    assert snapshot["watchdog_interval"] == coordinator._timeout * coordinator.missed_package_count


async def test_failed_reconnects_and_unload_shut_each_coap_context_down_once(
    hass: HomeAssistant,
) -> None:
    """Run reconnect and unload with real library clients and fake transports."""
    contexts = [AsyncMock(spec=Context) for _ in range(3)]
    with patch.object(Context, "create_client_context", side_effect=contexts):
        old_client, *replacements = [await CoAPClient.create(TEST_HOST, sync=False) for _ in contexts]
    coordinator = _make_coordinator(hass, client=old_client)

    with (
        patch.object(CoAPClient, "create", side_effect=replacements),
        patch.object(CoAPClient, "get_status", side_effect=RuntimeError("status failed")),
    ):
        await coordinator._do_reconnect()
        await coordinator._do_reconnect()
        await coordinator.async_shutdown()

    for context in contexts:
        context.shutdown.assert_awaited_once()


async def test_unload_cancels_reconnect_during_transport_shutdown(hass: HomeAssistant) -> None:
    """Unload waits for the same teardown without allowing a reconnect to continue."""
    context = AsyncMock(spec=Context)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_shutdown() -> None:
        started.set()
        await release.wait()

    context.shutdown.side_effect = slow_shutdown
    with patch.object(Context, "create_client_context", return_value=context):
        client = await CoAPClient.create(TEST_HOST, sync=False)
    coordinator = _make_coordinator(hass, client=client)

    with patch.object(CoAPClient, "create") as create:
        await coordinator._async_reconnect()
        reconnect = coordinator._reconnect_task
        assert reconnect is not None
        await started.wait()
        unload = hass.async_create_task(coordinator.async_shutdown())
        with pytest.raises(asyncio.CancelledError):
            await reconnect
        release.set()
        await unload

    create.assert_not_called()
    context.shutdown.assert_awaited_once()


async def test_shutdown_failure_after_timeout_is_retrieved(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The real client handles a transport error after the coordinator's wait ends."""
    context = AsyncMock(spec=Context)
    release = asyncio.Event()

    async def failing_shutdown() -> None:
        await release.wait()
        raise RuntimeError("late transport failure")

    context.shutdown.side_effect = failing_shutdown
    with patch.object(Context, "create_client_context", return_value=context):
        client = await CoAPClient.create(TEST_HOST, sync=False)
    coordinator = _make_coordinator(hass, client=client)

    with caplog.at_level(logging.DEBUG, logger="philips_airctrl.coap.client"):
        with patch(f"{_COORD}.SHUTDOWN_TIMEOUT", 0.01):
            await coordinator.async_shutdown()
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    context.shutdown.assert_awaited_once()
    assert "CoAP context shutdown failed: RuntimeError('late transport failure')" in caplog.text
