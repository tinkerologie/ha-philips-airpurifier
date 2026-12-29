"""Tests for Philips AirPurifier config flow."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, call, patch

import probatio
import pytest

from custom_components.philips_airpurifier.const import (
    CONF_DEVICE_ID,
    CONF_MAC,
    CONF_MISSED_PACKAGE_COUNT,
    CONF_MODEL,
    CONF_STATUS,
    CONF_UPDATE_WATCHDOG,
    DOMAIN,
    OPT_FILTER_WARNING_ACK,
    PhilipsApi,
)
from homeassistant import data_entry_flow
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    MOCK_STATUS_GEN1,
    TEST_DEVICE_ID,
    TEST_HOST,
    TEST_MAC,
    TEST_MAC_FORMATTED,
    TEST_MODEL,
    TEST_NAME,
)

from tests.harness import MockConfigEntry


@pytest.fixture(autouse=True)
def _no_real_entry_setup() -> object:
    """Neutralize the entry setup that the test harness runs after a flow.

    Config-flow tests create real config entries; the harness then sets them up,
    which would otherwise instantiate a real CoAP client and open a network
    socket. Patching the integration's client (and the observe start) keeps that
    automatic setup offline without affecting the flow assertions.
    """
    client = AsyncMock()
    client.get_status = AsyncMock(return_value=(MOCK_STATUS_GEN1.copy(), 60))
    client.set_control_values = AsyncMock()
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()
    with (
        patch("custom_components.philips_airpurifier.CoAPClient") as mock_setup_client_cls,
        patch(
            "custom_components.philips_airpurifier.coordinator.PhilipsAirPurifierCoordinator._start_observing",
        ),
    ):
        mock_setup_client_cls.create = AsyncMock(return_value=client)
        mock_setup_client_cls.return_value = client
        yield


async def test_user_flow_success(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test successful user flow."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: TEST_HOST},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"{TEST_MODEL} {TEST_NAME}"
    assert result["data"][CONF_HOST] == TEST_HOST
    assert result["data"][CONF_MODEL] == TEST_MODEL
    assert result["data"][CONF_NAME] == TEST_NAME
    assert result["data"][CONF_DEVICE_ID] == TEST_DEVICE_ID
    assert result["data"][CONF_STATUS] == MOCK_STATUS_GEN1


async def test_user_flow_invalid_host(hass: HomeAssistant) -> None:
    """Test user flow with invalid host."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "invalid host!@#"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "invalid_host"}


async def test_user_flow_timeout(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test user flow shows cannot_connect error when connection times out."""
    mock_coap_client_config_flow.get_status.side_effect = TimeoutError

    # The timeout wraps the create+get_status calls. The simplest approach:
    # make CoAPClient.create raise TimeoutError. The nudge fallback probes
    # sys/dev/info; stub it to fail so the flow falls back to cannot_connect.
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.CoAPClient",
        ) as mock_cls,
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(side_effect=TimeoutError),
        ),
    ):
        mock_cls.create = AsyncMock(side_effect=TimeoutError)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_user_flow_status_nudge_fallback(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test user flow recovers via nudge when the status read times out.

    Devices like the CX7550 never answer a status read; the flow falls back to
    identifying the model via sys/dev/info and fetching status with a nudge.
    """
    cx7550_status = {
        PhilipsApi.NEW2_MODEL_ID: "CX7550/01",
        PhilipsApi.NEW2_NAME: "Büro",
        PhilipsApi.DEVICE_ID: TEST_DEVICE_ID,
        PhilipsApi.WIFI_VERSION: "AWS_Philips_AIR_Combo@86",
        PhilipsApi.NEW2_POWER: 1,
    }
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status",
            AsyncMock(side_effect=TimeoutError),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"modelid": "CX7550/01", "name": "Büro"}),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status_with_nudge",
            AsyncMock(return_value=cx7550_status),
        ),
        # Entry setup for a nudge device also opens a nudge session in the coordinator.
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(cx7550_status, AsyncMock())),
        ),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "CX7550"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("model_id", "model", "wifi_version", "nudge"),
    [
        ("CX5120/11", "CX5120", "AWS_Philips_AIR@86.1", [("D03105", 0), ("D03105", 100)]),
        ("CX3550/01", "CX3550", "AWS_Philips_AIR_Combo@86", [("D03105", 0), ("D03105", 100)]),
        ("HU5710/00", "HU5710", "AWS_Philips_AIR_Combo@86", [("D03130", 0), ("D03130", 100)]),
        ("AMF970/10", "AMF970", "AWS_Philips_AIR_Combo@86", [("D03130", 0), ("D03130", 100)]),
    ],
)
async def test_push_only_setup_after_status_timeout(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
    model_id: str,
    model: str,
    wifi_version: str,
    nudge: list[tuple[str, int]],
) -> None:
    """Set up a push-only model using a push from one of its existing controls."""
    status = {
        PhilipsApi.NEW2_MODEL_ID: model_id,
        PhilipsApi.NEW2_NAME: "Philips device",
        PhilipsApi.DEVICE_ID: TEST_DEVICE_ID,
        PhilipsApi.WIFI_VERSION: wifi_version,
        PhilipsApi.NEW2_POWER: 1,
    }
    setting_changed = asyncio.Event()
    actions: list[str] = []

    async def observe() -> AsyncIterator[dict[str, str | int]]:
        actions.append("observe")
        await setting_changed.wait()
        yield status

    async def set_control_value(key: str, value: int) -> bool:
        actions.append("write")
        if (key, value) == nudge[0]:
            setting_changed.set()
        return True

    client = mock_coap_client_config_flow
    client.get_status.side_effect = TimeoutError
    client.get_device_info = AsyncMock(return_value={"modelid": model_id, "name": "Philips device"})
    client.observe_status = MagicMock(side_effect=observe)
    client.set_control_value.side_effect = set_control_value

    with (
        patch("custom_components.philips_airpurifier.client.CoAPClient.create", AsyncMock(return_value=client)),
        patch("custom_components.philips_airpurifier.client._NUDGE_REGISTER_DELAY", 0),
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(status, client)),
        ),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input={CONF_HOST: TEST_HOST})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == model
    client.get_device_info.assert_awaited_once()
    assert actions == ["observe", "write", "write"]
    assert client.set_control_value.await_args_list == [call(key, value) for key, value in nudge]


async def test_user_flow_status_nudge_fallback_hu1509(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test the HU1509 recovers via nudge when newer firmware never answers a read.

    Some HU1509/HU1510 units on newer firmware behave like the CX7550:
    push-only, never answering a plain status read.
    """
    hu1509_status = {
        PhilipsApi.NEW2_MODEL_ID: "HU1509/10",
        PhilipsApi.NEW2_NAME: "Bedroom",
        PhilipsApi.DEVICE_ID: TEST_DEVICE_ID,
        PhilipsApi.WIFI_VERSION: "AWS_Philips_AIR_Combo@86",
        PhilipsApi.NEW2_POWER: 1,
    }
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status",
            AsyncMock(side_effect=TimeoutError),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"modelid": "HU1509/10", "name": "Bedroom"}),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status_with_nudge",
            AsyncMock(return_value=hu1509_status),
        ),
        # Entry setup for a nudge device also opens a nudge session in the coordinator.
        patch(
            "custom_components.philips_airpurifier.coordinator.async_open_client_with_nudge",
            AsyncMock(return_value=(hu1509_status, AsyncMock())),
        ),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "HU1509"


async def test_user_flow_nudge_fetch_fails(
    hass: HomeAssistant,
) -> None:
    """Test the flow aborts cleanly when the nudge-based fetch fails."""
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status",
            AsyncMock(side_effect=TimeoutError),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"modelid": "CX7550/01", "name": "Büro"}),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status_with_nudge",
            AsyncMock(side_effect=Exception("nudge failed")),
        ),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_user_flow_nudge_not_supported_model(
    hass: HomeAssistant,
) -> None:
    """Test timeout + a non-nudge model falls back to cannot_connect."""
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_status",
            AsyncMock(side_effect=TimeoutError),
        ),
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"modelid": "AC3858/51", "name": "Living Room"}),
        ),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_user_flow_unknown_error(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test user flow when connection fails with unknown error.

    Generic exceptions are wrapped as CannotConnect, then caught
    and shown as errors[CONF_HOST] = "cannot_connect".
    """
    mock_coap_client_config_flow.get_status.side_effect = Exception("Unknown error")

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(side_effect=Exception("Unknown error"))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_user_flow_model_unsupported(
    hass: HomeAssistant,
) -> None:
    """Test user flow with unsupported model."""
    unsupported_status = MOCK_STATUS_GEN1.copy()
    unsupported_status["modelid"] = "UNSUPPORTED_MODEL"

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(unsupported_status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "model_unsupported"


async def test_user_flow_model_family_supported(
    hass: HomeAssistant,
) -> None:
    """Test user flow accepts AC0650/10 via AC0650 family fallback."""
    ac0650_status = MOCK_STATUS_GEN1.copy()
    ac0650_status["modelid"] = "AC0650/10"

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(ac0650_status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "AC0650"


async def test_user_flow_model_family_supported_ac2210(
    hass: HomeAssistant,
) -> None:
    """Test user flow accepts AC2210/10 via AC2210 family fallback."""
    ac2210_status = MOCK_STATUS_GEN1.copy()
    ac2210_status["modelid"] = "AC2210/10"

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(ac2210_status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "AC2210"


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test user flow when device is already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: TEST_HOST},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_dhcp_discovery_success(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test successful DHCP discovery flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress=TEST_MAC,
            hostname="philips-air",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "model": TEST_MODEL,
        "name": TEST_NAME,
    }

    # Confirm the device
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"{TEST_MODEL} {TEST_NAME}"
    assert result["data"][CONF_HOST] == TEST_HOST
    assert result["data"][CONF_MODEL] == TEST_MODEL
    assert result["data"][CONF_NAME] == TEST_NAME
    assert result["data"][CONF_DEVICE_ID] == TEST_DEVICE_ID
    assert result["data"][CONF_STATUS] == MOCK_STATUS_GEN1


async def test_dhcp_discovery_timeout(hass: HomeAssistant) -> None:
    """Test DHCP discovery with timeout aborts as cannot_connect."""
    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.CoAPClient",
        ) as mock_cls,
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(side_effect=TimeoutError),
        ),
    ):
        mock_cls.create = AsyncMock(side_effect=TimeoutError)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "cannot_connect"


async def test_dhcp_discovery_model_unsupported(hass: HomeAssistant) -> None:
    """Test DHCP discovery with unsupported model."""
    unsupported_status = MOCK_STATUS_GEN1.copy()
    unsupported_status["modelid"] = "UNSUPPORTED_MODEL"

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(unsupported_status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "model_unsupported"


async def test_dhcp_discovery_already_configured(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test DHCP discovery when device is already configured - should update host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress=TEST_MAC,
            hostname="philips-air",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # Check that the host was updated and the MAC stored for future matching
    assert entry.data[CONF_HOST] == TEST_HOST
    assert entry.data[CONF_MAC] == TEST_MAC_FORMATTED


async def test_dhcp_discovery_mac_match_verifies_candidate_ip_before_updating(
    hass: HomeAssistant,
) -> None:
    """Test DHCP discovery of a known device (by MAC) with a new IP verifies the candidate IP."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"device_id": TEST_DEVICE_ID, "modelid": TEST_MODEL}),
        ) as mock_info,
        patch(
            "custom_components.philips_airpurifier.config_flow.CoAPClient",
        ) as mock_cls,
    ):
        mock_cls.create = AsyncMock(side_effect=AssertionError("must not open full CoAP status probe"))

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == TEST_HOST
    mock_info.assert_awaited_once_with(TEST_HOST)
    mock_cls.create.assert_not_called()


@pytest.mark.parametrize(
    "probe_error",
    [ConnectionRefusedError("ECONNREFUSED"), TimeoutError("timed out")],
)
async def test_dhcp_discovery_mac_match_rejects_unreachable_candidate_ip(
    hass: HomeAssistant,
    probe_error: Exception,
) -> None:
    """Test DHCP discovery does not overwrite host if candidate IP refuses connection or times out."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(side_effect=probe_error),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.1.172",
                macaddress=TEST_MAC,
                hostname="",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert entry.data[CONF_HOST] == "192.168.1.200"
    reload_mock.assert_not_called()


async def test_dhcp_discovery_mac_match_rejects_different_device_id(
    hass: HomeAssistant,
) -> None:
    """Test DHCP discovery does not overwrite host if candidate IP reports a different device ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(return_value={"device_id": "different-device-id", "modelid": TEST_MODEL}),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.1.172",
                macaddress=TEST_MAC,
                hostname="",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert entry.data[CONF_HOST] == "192.168.1.200"
    reload_mock.assert_not_called()


async def test_dhcp_discovery_does_not_overwrite_dns_hostname(
    hass: HomeAssistant,
) -> None:
    """Test DHCP discovery preserves a configured DNS hostname instead of overwriting with an IP."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "mxchip.lan",
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.1.172",
                macaddress=TEST_MAC,
                hostname="",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "mxchip.lan"
    reload_mock.assert_not_called()


async def test_dhcp_discovery_unique_id_match_preserves_dns_hostname(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test DHCP unique_id match backfills MAC without overwriting a configured DNS hostname."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "mxchip.lan",
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress=TEST_MAC,
            hostname="mxchip",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "mxchip.lan"
    assert entry.data[CONF_MAC] == TEST_MAC_FORMATTED


async def test_dhcp_discovery_ignores_locally_administered_mac(
    hass: HomeAssistant,
) -> None:
    """Test locally administered MACs (e.g. repeater/proxy-ARP) never match or get stored."""
    local_mac = "ced84306128a"
    local_mac_formatted = "ce:d8:43:06:12:8a"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "mxchip.lan",
            CONF_MAC: local_mac_formatted,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.CoAPClient",
        ) as mock_cls,
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(side_effect=ConnectionRefusedError("ECONNREFUSED")),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload_mock,
    ):
        mock_cls.create = AsyncMock(side_effect=ConnectionRefusedError("ECONNREFUSED"))

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip="192.168.1.172",
                macaddress=local_mac,
                hostname="",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert entry.data[CONF_HOST] == "mxchip.lan"
    reload_mock.assert_not_called()


async def test_dhcp_discovery_does_not_store_locally_administered_mac_on_create(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test creating an entry from DHCP with a locally administered MAC omits CONF_MAC."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress="ced84306128a",
            hostname="mxchip",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MAC not in result["data"]


async def test_reconfigure_clears_locally_administered_mac(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test reconfiguring an entry strips a stale locally administered CONF_MAC."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.172",
            CONF_MAC: "ce:d8:43:06:12:8a",
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "mxchip.lan"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "mxchip.lan"
    assert CONF_MAC not in entry.data


async def test_reconfigure_preserves_universally_administered_mac(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test reconfiguring an entry keeps a valid universally administered CONF_MAC."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "mxchip.lan"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "mxchip.lan"
    assert entry.data[CONF_MAC] == TEST_MAC_FORMATTED


async def test_dhcp_discovery_handles_malformed_mac(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test DHCP discovery gracefully handles a non-hex malformed MAC string."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress="not-a-mac",
            hostname="mxchip",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


async def test_dhcp_discovery_host_match_backfills_mac(
    hass: HomeAssistant,
) -> None:
    """Test DHCP discovery backfills the MAC on a legacy entry matched by host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        mock_cls.create = AsyncMock(side_effect=AssertionError("must not connect"))

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_MAC] == TEST_MAC_FORMATTED
    mock_cls.create.assert_not_called()


async def test_dhcp_discovery_known_device_unchanged_no_reload(
    hass: HomeAssistant,
) -> None:
    """Test DHCP discovery of a known device with unchanged data does not reload."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MAC: TEST_MAC_FORMATTED,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    reload_mock.assert_not_called()


async def test_user_flow_known_host_aborts_without_probe(
    hass: HomeAssistant,
) -> None:
    """Test user flow aborts for an already configured host without probing it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        mock_cls.create = AsyncMock(side_effect=AssertionError("must not connect"))

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_cls.create.assert_not_called()


async def test_dhcp_discovery_unknown_error(hass: HomeAssistant) -> None:
    """Test DHCP discovery with unknown error aborts as cannot_connect."""
    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(side_effect=Exception("Unknown error"))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "cannot_connect"


async def test_reconfigure_flow_success(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test successful reconfigure flow updates host for same device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.200",
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == TEST_HOST
    assert entry.data[CONF_DEVICE_ID] == TEST_DEVICE_ID
    reload_mock.assert_called_once_with(entry.entry_id)


async def test_reconfigure_flow_invalid_host(
    hass: HomeAssistant,
) -> None:
    """Test reconfigure flow rejects invalid host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "invalid host!@#"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_HOST: "invalid_host"}


async def test_reconfigure_flow_cannot_connect(
    hass: HomeAssistant,
) -> None:
    """Test reconfigure flow shows cannot_connect on status fetch errors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.philips_airpurifier.config_flow.CoAPClient",
        ) as mock_cls,
        patch(
            "custom_components.philips_airpurifier.config_flow.async_fetch_device_info",
            AsyncMock(side_effect=TimeoutError),
        ),
    ):
        mock_cls.create = AsyncMock(side_effect=TimeoutError)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: "192.168.1.201"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_reconfigure_flow_config_entry_not_ready(
    hass: HomeAssistant,
) -> None:
    """Test reconfigure flow shows cannot_connect on ConfigEntryNotReady."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(side_effect=Exception("Unknown error"))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: "192.168.1.201"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_HOST: "cannot_connect"}


async def test_reconfigure_flow_different_device_abort(
    hass: HomeAssistant,
) -> None:
    """Test reconfigure flow aborts when host belongs to a different device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    other_status = {**MOCK_STATUS_GEN1, PhilipsApi.DEVICE_ID: "different-device-id"}

    with patch(
        "custom_components.philips_airpurifier.config_flow.CoAPClient",
    ) as mock_cls:
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(other_status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: "192.168.1.202"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "different_device"


async def test_confirm_step(
    hass: HomeAssistant,
    mock_coap_client_config_flow: AsyncMock,
) -> None:
    """Test the confirm step after DHCP discovery."""
    # Start DHCP discovery
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=TEST_HOST,
            macaddress=TEST_MAC,
            hostname="philips-air",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert "model" in result["description_placeholders"]
    assert "name" in result["description_placeholders"]

    # Confirm
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_host_valid_ipv4(hass: HomeAssistant) -> None:
    """Test that valid IPv4 addresses are accepted."""
    from custom_components.philips_airpurifier.config_flow import host_valid

    assert host_valid("192.168.1.1") is True
    assert host_valid("10.0.0.1") is True
    assert host_valid("172.16.0.1") is True


async def test_host_valid_ipv6(hass: HomeAssistant) -> None:
    """Test that valid IPv6 addresses are accepted."""
    from custom_components.philips_airpurifier.config_flow import host_valid

    assert host_valid("2001:0db8:85a3:0000:0000:8a2e:0370:7334") is True
    assert host_valid("::1") is True
    assert host_valid("fe80::1") is True


async def test_host_valid_hostname(hass: HomeAssistant) -> None:
    """Test that valid hostnames are accepted."""
    from custom_components.philips_airpurifier.config_flow import host_valid

    assert host_valid("philips-air") is True
    assert host_valid("philips.local") is True
    assert host_valid("my-device-123") is True


async def test_host_invalid(hass: HomeAssistant) -> None:
    """Test that invalid hosts are rejected."""
    from custom_components.philips_airpurifier.config_flow import host_valid

    assert host_valid("invalid host!") is False
    assert host_valid("host@name") is False
    assert host_valid("host#name") is False
    assert host_valid("") is False
    assert host_valid("host..name") is False  # Double dot means empty segment


async def test_user_flow_model_long_supported_branch(hass: HomeAssistant) -> None:
    """Test user flow resolves model via model_long key branch."""
    status = MOCK_STATUS_GEN1.copy()
    status["modelid"] = "SYNTH"
    status["WifiVersion"] = "LONGKEY@1.0.0"

    with (
        patch("custom_components.philips_airpurifier.config_flow.CoAPClient") as mock_cls,
        patch.dict(
            "custom_components.philips_airpurifier.config_flow.DEVICE_MODELS",
            {"SYNTH LONGKEY": object()},
            clear=False,
        ),
    ):
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "SYNTH LONGKEY"


async def test_dhcp_flow_model_family_supported_branch(hass: HomeAssistant) -> None:
    """Test DHCP flow resolves model via model_family key branch."""
    status = MOCK_STATUS_GEN1.copy()
    status["modelid"] = "FAM001-EXTRA"
    status["WifiVersion"] = "IRRELEVANT@1.0.0"

    with (
        patch("custom_components.philips_airpurifier.config_flow.CoAPClient") as mock_cls,
        patch.dict(
            "custom_components.philips_airpurifier.config_flow.DEVICE_MODELS",
            {"FAM001": object()},
            clear=False,
        ),
    ):
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


async def test_dhcp_flow_model_long_supported_branch(hass: HomeAssistant) -> None:
    """Test DHCP flow resolves model via model_long key branch."""
    status = MOCK_STATUS_GEN1.copy()
    status["modelid"] = "DHCPX"
    status["WifiVersion"] = "DHCPLONG@2.0.0"

    with (
        patch("custom_components.philips_airpurifier.config_flow.CoAPClient") as mock_cls,
        patch.dict(
            "custom_components.philips_airpurifier.config_flow.DEVICE_MODELS",
            {"DHCPX DHCPLONG": object()},
            clear=False,
        ),
    ):
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=TEST_HOST,
                macaddress=TEST_MAC,
                hostname="philips-air",
            ),
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


async def test_user_flow_model_family_supported_branch(hass: HomeAssistant) -> None:
    """Test user flow resolves model via model_family key branch."""
    status = MOCK_STATUS_GEN1.copy()
    status["modelid"] = "USR123-EXT"
    status["WifiVersion"] = "WHATEVER@1.0.0"

    with (
        patch("custom_components.philips_airpurifier.config_flow.CoAPClient") as mock_cls,
        patch.dict(
            "custom_components.philips_airpurifier.config_flow.DEVICE_MODELS",
            {"USR123": object()},
            clear=False,
        ),
    ):
        client = AsyncMock()
        client.get_status = AsyncMock(return_value=(status, 60))
        client.shutdown = AsyncMock()
        mock_cls.create = AsyncMock(return_value=client)

        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: TEST_HOST},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow_update_watchdog_available(
    hass: HomeAssistant,
) -> None:
    """Test update watchdog option uses 2026.12 selectors and conditional visibility."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    data_schema = result["data_schema"]
    assert data_schema is not None
    serialized = probatio.to_field_list(data_schema, custom_serializer=cv.custom_serializer)
    data_entry_flow.add_visible_conditions_to_serialized_schema(data_schema, serialized)
    fields = {field["name"]: field for field in serialized}

    assert fields[CONF_UPDATE_WATCHDOG]["selector"] == {"boolean": {}}
    assert fields[CONF_MISSED_PACKAGE_COUNT]["selector"] == {
        "number": {
            "min": 1.0,
            "max": 20.0,
            "step": 1.0,
            "mode": "box",
            "unit_of_measurement": "intervals",
            "translation_key": CONF_MISSED_PACKAGE_COUNT,
        }
    }
    assert fields[CONF_MISSED_PACKAGE_COUNT]["visible"] == {
        "field": CONF_UPDATE_WATCHDOG,
        "value": True,
    }
    assert fields[CONF_MISSED_PACKAGE_COUNT]["description"] == {"suggested_value": 3}


async def test_options_flow_update_watchdog_can_be_disabled(
    hass: HomeAssistant,
) -> None:
    """Test disabling watchdog preserves saved threshold and unrelated options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        options={
            CONF_UPDATE_WATCHDOG: True,
            CONF_MISSED_PACKAGE_COUNT: 8,
            OPT_FILTER_WARNING_ACK: True,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_UPDATE_WATCHDOG: False},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_UPDATE_WATCHDOG] is False
    assert entry.options[CONF_MISSED_PACKAGE_COUNT] == 8
    assert entry.options[OPT_FILTER_WARNING_ACK] is True


async def test_options_flow_missed_package_count_can_be_configured(
    hass: HomeAssistant,
) -> None:
    """Test threshold saves as int override and omits override when reset to model default."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: TEST_MODEL,
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_UPDATE_WATCHDOG: True, CONF_MISSED_PACKAGE_COUNT: 10.0},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MISSED_PACKAGE_COUNT] == 10
    assert isinstance(entry.options[CONF_MISSED_PACKAGE_COUNT], int)

    # Resetting back to the model default (3) removes the explicit override.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_UPDATE_WATCHDOG: True, CONF_MISSED_PACKAGE_COUNT: 3.0},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MISSED_PACKAGE_COUNT not in entry.options


async def test_options_flow_model_default_prefilled_and_not_clobbered(
    hass: HomeAssistant,
) -> None:
    """Test AC3039 pre-fills its model default (10) and submitting unchanged keeps inheriting it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: "AC3039",
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    data_schema = result["data_schema"]
    assert data_schema is not None
    serialized = probatio.to_field_list(data_schema, custom_serializer=cv.custom_serializer)
    fields = {field["name"]: field for field in serialized}
    assert fields[CONF_MISSED_PACKAGE_COUNT]["description"] == {"suggested_value": 10}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_UPDATE_WATCHDOG: True, CONF_MISSED_PACKAGE_COUNT: 10},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_UPDATE_WATCHDOG] is True
    assert CONF_MISSED_PACKAGE_COUNT not in entry.options


async def test_options_flow_status_nudge_model_omits_threshold(
    hass: HomeAssistant,
) -> None:
    """Test status-nudge models route to the nudge step without a threshold control."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL: "CX7550",
            CONF_NAME: TEST_NAME,
            CONF_DEVICE_ID: TEST_DEVICE_ID,
            CONF_STATUS: MOCK_STATUS_GEN1,
        },
        options={OPT_FILTER_WARNING_ACK: True},
        unique_id=TEST_DEVICE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "nudge"
    data_schema = result["data_schema"]
    assert data_schema is not None
    serialized = probatio.to_field_list(data_schema, custom_serializer=cv.custom_serializer)
    fields = {field["name"]: field for field in serialized}
    assert list(fields) == [CONF_UPDATE_WATCHDOG]
    assert fields[CONF_UPDATE_WATCHDOG]["selector"] == {"boolean": {}}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_UPDATE_WATCHDOG: False},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_UPDATE_WATCHDOG: False,
        OPT_FILTER_WARNING_ACK: True,
    }
