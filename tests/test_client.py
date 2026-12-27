"""Tests for the CoAP client helpers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch
import warnings

import pytest

from custom_components.philips_airpurifier import client as client_module
from custom_components.philips_airpurifier.client import (
    async_create_client,
    async_fetch_device_info,
    async_fetch_status_with_nudge,
    async_open_client_with_nudge,
)

_CLIENT = "custom_components.philips_airpurifier.client"


async def _aiter(items: list[Any]) -> AsyncIterator[Any]:
    """Yield the given items as an async iterator."""
    for item in items:
        yield item


async def _aiter_raises(exc: Exception) -> AsyncIterator[Any]:
    """Raise the given exception on first iteration (after yielding nothing)."""
    if False:  # pragma: no cover - makes this a generator without yielding
        yield None
    raise exc


async def test_async_fetch_device_info_returns_library_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Device info comes from CoAPClient.get_device_info with sync disabled and UDP transports."""
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["simple6"])
    info = {"modelid": "CX7550/01", "name": "Büro", "device_id": "abc"}
    client = MagicMock()
    client.get_device_info = AsyncMock(return_value=info)
    client.shutdown = AsyncMock()
    create = AsyncMock(return_value=client)

    result = await async_fetch_device_info("1.2.3.4", create_client=create)

    assert result == info
    create.assert_awaited_once_with("1.2.3.4", sync=False, transports=["simple6"])
    client.shutdown.assert_awaited()


async def test_async_fetch_device_info_shuts_down_on_read_error() -> None:
    """A failing get_device_info still shuts the client down and propagates."""
    client = MagicMock()
    client.get_device_info = AsyncMock(side_effect=RuntimeError("read rejected"))
    client.shutdown = AsyncMock()
    create = AsyncMock(return_value=client)

    with pytest.raises(RuntimeError, match="read rejected"):
        await async_fetch_device_info("1.2.3.4", create_client=create)

    client.shutdown.assert_awaited()


async def test_async_fetch_device_info_times_out_and_shuts_down() -> None:
    """A hanging get_device_info honours timeout and shuts the client down."""
    client = MagicMock()

    async def _hang() -> dict[str, str]:
        await asyncio.sleep(10)
        return {}  # pragma: no cover

    client.get_device_info = AsyncMock(side_effect=_hang)
    client.shutdown = AsyncMock()
    create = AsyncMock(return_value=client)

    with pytest.raises(TimeoutError):
        await async_fetch_device_info("1.2.3.4", timeout=0.01, create_client=create)

    client.shutdown.assert_awaited()


async def test_async_fetch_device_info_propagates_create_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing client creation propagates and no client is created to shut down."""
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["simple6"])
    create = AsyncMock(side_effect=TimeoutError("connect timed out"))

    with pytest.raises(TimeoutError, match="connect timed out"):
        await async_fetch_device_info("1.2.3.4", create_client=create)

    create.assert_awaited_once_with("1.2.3.4", sync=False, transports=["simple6"])


async def test_async_open_client_with_nudge_handoff_keeps_client_open() -> None:
    """Handoff returns the same client without shutting it down."""
    status = {"D01S05": "CX7550/01", "D03102": 1}
    client = MagicMock()
    client.observe_status = MagicMock(return_value=_aiter([status]))
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
    ):
        returned_status, returned_client = await async_open_client_with_nudge(
            "1.2.3.4", [("D03105", 0), ("D03105", 115)]
        )

    assert returned_status == status
    assert returned_client is client
    client.shutdown.assert_not_awaited()


async def test_async_open_client_with_nudge_timeout_shuts_down() -> None:
    """A failed nudge closes the client before raising."""
    client = MagicMock()
    client.observe_status = MagicMock(side_effect=lambda: _aiter([]))
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
        patch(f"{_CLIENT}._NUDGE_WAIT_TIMEOUT", 0.01),
        pytest.raises(TimeoutError, match="no status push from 1.2.3.4"),
    ):
        await async_open_client_with_nudge("1.2.3.4", [("D03105", 0)])

    client.shutdown.assert_awaited()


async def test_async_fetch_status_with_nudge_success() -> None:
    """Test the observe-plus-nudge fetch returns the first pushed status."""
    status = {"D01S05": "CX7550/01", "D03102": 1}
    client = MagicMock()
    client.observe_status = MagicMock(return_value=_aiter([status]))
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
    ):
        result = await async_fetch_status_with_nudge("1.2.3.4", [("D03105", 0), ("D03105", 115)])

    assert result == status
    client.set_control_value.assert_awaited()
    client.shutdown.assert_awaited()


async def test_async_fetch_status_with_nudge_timeout() -> None:
    """Test the nudge fetch raises a descriptive TimeoutError when no push arrives."""
    client = MagicMock()
    client.observe_status = MagicMock(side_effect=lambda: _aiter([]))
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
        patch(f"{_CLIENT}._NUDGE_WAIT_TIMEOUT", 0.01),
        pytest.raises(TimeoutError, match="no status push from 1.2.3.4"),
    ):
        await async_fetch_status_with_nudge("1.2.3.4", [("D03105", 0)])

    client.shutdown.assert_awaited()


async def test_async_fetch_status_with_nudge_write_failure_is_logged() -> None:
    """A failing control write is swallowed; a later push still succeeds."""
    status = {"D01S05": "CX7550/01"}
    client = MagicMock()
    client.observe_status = MagicMock(return_value=_aiter([status]))
    client.set_control_value = AsyncMock(side_effect=RuntimeError("write rejected"))
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
    ):
        result = await async_fetch_status_with_nudge("1.2.3.4", [("D03105", 0)])

    assert result == status
    client.set_control_value.assert_awaited()
    client.shutdown.assert_awaited()


async def test_async_fetch_status_with_nudge_observe_error_is_logged() -> None:
    """An observe-stream error is swallowed and surfaces as a nudge timeout."""
    client = MagicMock()
    client.observe_status = MagicMock(side_effect=lambda: _aiter_raises(RuntimeError("stream died")))
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
        patch(f"{_CLIENT}._NUDGE_WAIT_TIMEOUT", 0.01),
        pytest.raises(TimeoutError, match="no status push from 1.2.3.4"),
    ):
        await async_fetch_status_with_nudge("1.2.3.4", [("D03105", 0)])

    client.shutdown.assert_awaited()


@pytest.mark.unit
@pytest.mark.parametrize("resting_result", [True, False, None, RuntimeError("resting write failed")])
async def test_nudge_snapshot_uses_only_the_acknowledged_resting_value(
    resting_result: bool | None | Exception,
) -> None:
    """Publish an acknowledged restoration under the bare key without mutating the push."""
    status = {"D03105": 0, "D03102": 1}
    client = MagicMock()
    client.observe_status.return_value = _aiter([status])
    client.set_control_value = AsyncMock(side_effect=[True, resting_result])
    client.shutdown = AsyncMock()

    with patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0):
        result = await async_fetch_status_with_nudge(
            "1.2.3.4", [("D03105#2", 0), ("D03105#2", 115)], create_client=AsyncMock(return_value=client)
        )

    assert result == {"D03105": 115 if resting_result is True else 0, "D03102": 1}
    assert status == {"D03105": 0, "D03102": 1}
    assert client.set_control_value.await_args_list == [call("D03105", 0), call("D03105", 115)]
    client.shutdown.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.parametrize(("stalled_value", "expected"), [(0, 115), (115, 0)])
async def test_nudge_write_timeout_preserves_restoration(
    monkeypatch: pytest.MonkeyPatch, stalled_value: int, expected: int
) -> None:
    """A stalled write neither prevents restoration nor counts as an acknowledgement."""
    import custom_components.philips_airpurifier.client as client_module

    never = asyncio.Event()

    async def write(_key: str, value: int) -> bool:
        if value == stalled_value:
            await never.wait()
        return True

    client = MagicMock()
    client.observe_status.return_value = _aiter([{"D03105": 0}])
    client.set_control_value = AsyncMock(side_effect=write)
    client.shutdown = AsyncMock()
    monkeypatch.setattr(client_module, "_NUDGE_WRITE_TIMEOUT", 0.01, raising=False)
    monkeypatch.setattr(client_module, "_NUDGE_REGISTER_DELAY", 0)

    result = await asyncio.wait_for(
        async_fetch_status_with_nudge(
            "1.2.3.4", [("D03105", 0), ("D03105", 115)], create_client=AsyncMock(return_value=client)
        ),
        timeout=1,
    )

    assert result["D03105"] == expected
    assert client.set_control_value.await_args_list == [call("D03105", 0), call("D03105", 115)]
    client.shutdown.assert_awaited_once()


@pytest.mark.unit
async def test_nudge_exhausts_attempts_when_writes_stall_without_a_push(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lost write cannot wedge setup or keep the temporary client open."""
    import custom_components.philips_airpurifier.client as client_module

    never = asyncio.Event()

    async def write(_key: str, _value: int) -> None:
        await never.wait()

    client = MagicMock()
    client.observe_status.side_effect = lambda: _aiter([])
    client.set_control_value = AsyncMock(side_effect=write)
    client.shutdown = AsyncMock()
    monkeypatch.setattr(client_module, "_NUDGE_WRITE_TIMEOUT", 0.01, raising=False)
    monkeypatch.setattr(client_module, "_NUDGE_WAIT_TIMEOUT", 0.01)
    monkeypatch.setattr(client_module, "_NUDGE_REGISTER_DELAY", 0)

    with pytest.raises(TimeoutError, match="no status push from 1.2.3.4 after 2 nudge attempts"):
        await asyncio.wait_for(
            async_fetch_status_with_nudge(
                "1.2.3.4", [("D03105", 0), ("D03105", 115)], create_client=AsyncMock(return_value=client)
            ),
            timeout=1,
        )

    assert client.set_control_value.await_args_list == [call("D03105", 0), call("D03105", 115)] * 2
    client.shutdown.assert_awaited_once()


@pytest.mark.unit
async def test_nudge_does_not_reuse_an_earlier_restoration_acknowledgement() -> None:
    """A failed restoration on the successful attempt leaves the snapshot as observed."""
    push_ready = asyncio.Event()
    writes = 0

    async def observe() -> AsyncIterator[dict[str, int]]:
        await push_ready.wait()
        yield {"D03105": 0}

    async def write(_key: str, _value: int) -> bool:
        nonlocal writes
        writes += 1
        if writes == 4:
            push_ready.set()
            return False
        return True

    client = MagicMock()
    client.observe_status.return_value = observe()
    client.set_control_value = AsyncMock(side_effect=write)
    client.shutdown = AsyncMock()

    with patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0), patch(f"{_CLIENT}._NUDGE_WAIT_TIMEOUT", 0.01):
        result = await async_fetch_status_with_nudge(
            "1.2.3.4", [("D03105", 0), ("D03105", 115)], create_client=AsyncMock(return_value=client)
        )

    assert result == {"D03105": 0}
    assert writes == 4


async def test_async_fetch_status_with_nudge_cancels_the_observation_on_timeout() -> None:
    """The observe task is cancelled and awaited, not left behind on timeout."""
    cleaned = asyncio.Event()

    async def _blocking_observer() -> AsyncIterator[Any]:
        try:
            await asyncio.Event().wait()
            yield None  # pragma: no cover - blocks before the first push
        finally:
            cleaned.set()

    client = MagicMock()
    client.observe_status = MagicMock(return_value=_blocking_observer())
    client.set_control_value = AsyncMock()
    client.shutdown = AsyncMock()

    with (
        patch(f"{_CLIENT}.async_create_client", AsyncMock(return_value=client)),
        patch(f"{_CLIENT}._NUDGE_REGISTER_DELAY", 0),
        patch(f"{_CLIENT}._NUDGE_WAIT_TIMEOUT", 0.01),
        pytest.raises(TimeoutError, match="no status push from 1.2.3.4"),
    ):
        await async_fetch_status_with_nudge("1.2.3.4", [("D03105", 0)])

    assert cleaned.is_set()
    client.shutdown.assert_awaited()


@pytest.mark.unit
async def test_nudge_reopens_observation_immediately_when_stream_ends_mid_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When attempt 1's observation dies mid-wait, reopen immediately and succeed on attempt 2."""
    attempt1_writes_done = asyncio.Event()
    attempt2_writes_done = asyncio.Event()
    write_count = 0
    observe_calls = 0

    async def observe_first() -> AsyncIterator[dict[str, int]]:
        await attempt1_writes_done.wait()
        if False:  # pragma: no cover - async generator that raises without yielding
            yield {}
        raise RuntimeError("stream died after attempt 1")

    async def observe_second() -> AsyncIterator[dict[str, int]]:
        await attempt2_writes_done.wait()
        yield {"D03105": 0}

    def next_observer() -> AsyncIterator[dict[str, int]]:
        nonlocal observe_calls
        observe_calls += 1
        return observe_first() if observe_calls == 1 else observe_second()

    async def write(_key: str, _value: int) -> bool:
        nonlocal write_count
        write_count += 1
        if write_count == 2:
            attempt1_writes_done.set()
        elif write_count == 4:
            attempt2_writes_done.set()
        return True

    client = MagicMock()
    client.observe_status = MagicMock(side_effect=next_observer)
    client.set_control_value = AsyncMock(side_effect=write)
    client.shutdown = AsyncMock()
    monkeypatch.setattr(client_module, "_NUDGE_REGISTER_DELAY", 0)
    monkeypatch.setattr(client_module, "_NUDGE_WAIT_TIMEOUT", 10.0)

    result = await asyncio.wait_for(
        async_fetch_status_with_nudge(
            "1.2.3.4", [("D03105", 0), ("D03105", 115)], create_client=AsyncMock(return_value=client)
        ),
        timeout=1.0,
    )

    assert result == {"D03105": 115}
    assert observe_calls == 2
    assert write_count == 4
    client.shutdown.assert_awaited_once()


@pytest.mark.unit
async def test_nudge_fails_immediately_when_final_attempt_observation_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When every attempt's observation ends without a push, raise TimeoutError without waiting."""
    client = MagicMock()
    client.observe_status = MagicMock(side_effect=lambda: _aiter_raises(RuntimeError("stream died")))
    client.set_control_value = AsyncMock(return_value=True)
    client.shutdown = AsyncMock()
    monkeypatch.setattr(client_module, "_NUDGE_REGISTER_DELAY", 0)
    monkeypatch.setattr(client_module, "_NUDGE_WAIT_TIMEOUT", 10.0)

    with pytest.raises(TimeoutError, match="no status push from 1.2.3.4 after 2 nudge attempts"):
        await asyncio.wait_for(
            async_fetch_status_with_nudge(
                "1.2.3.4", [("D03105", 0), ("D03105", 115)], create_client=AsyncMock(return_value=client)
            ),
            timeout=1.0,
        )

    assert client.observe_status.call_count == 2
    client.shutdown.assert_awaited_once()


@pytest.fixture(autouse=True)
def _reset_aiocoap_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset cached aiocoap client transports and environment override."""
    monkeypatch.setattr(client_module, "_aiocoap_default_transports", None)
    monkeypatch.delenv("AIOCOAP_CLIENT_TRANSPORT", raising=False)


async def test_default_transports_filter_to_udp_without_mutating_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default transport resolution keeps only UDP transports and leaves os.environ untouched."""
    from types import SimpleNamespace

    dummy_defaults = SimpleNamespace(
        get_default_clienttransports=lambda **kw: [
            "oscore",
            "tinydtls",
            "tcpclient",
            "tlsclient",
            "ws",
            "udp6",
        ]
    )
    with patch.dict("sys.modules", {"aiocoap.defaults": dummy_defaults}):
        transports = await client_module._async_get_coap_client_transports()
        # Second call uses cached value without re-resolving.
        cached = await client_module._async_get_coap_client_transports()

    assert transports == ["udp6"]
    assert cached == ["udp6"]
    assert "AIOCOAP_CLIENT_TRANSPORT" not in os.environ


@pytest.mark.parametrize(("platform", "expected"), [("linux", ["udp6"]), ("darwin", ["simple6"])])
def test_resolve_udp_transports_fallback_when_empty(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    expected: list[str],
) -> None:
    """Fall back to the platform UDP transport when aiocoap defaults yield no UDP transports."""
    from types import SimpleNamespace

    monkeypatch.setattr(client_module.sys, "platform", platform)
    dummy_defaults = SimpleNamespace(get_default_clienttransports=lambda **kw: ["tcpclient"])
    with patch.dict("sys.modules", {"aiocoap.defaults": dummy_defaults}):
        assert client_module._resolve_udp_transports() == expected


async def test_explicit_env_override_preloads_tinydtls_suppressing_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit AIOCOAP_CLIENT_TRANSPORT containing tinydtls preloads safely without SyntaxWarning."""
    monkeypatch.setenv("AIOCOAP_CLIENT_TRANSPORT", "tinydtls:udp6")

    def _mock_import(name: str) -> None:
        if name == "aiocoap.transports.tinydtls":
            warnings.warn_explicit(
                "'return' in a 'finally' block",
                category=SyntaxWarning,
                filename="tinydtls.py",
                lineno=228,
                module="aiocoap.transports.tinydtls",
            )

    monkeypatch.setattr(client_module.importlib, "import_module", _mock_import)

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        transports = await client_module._async_get_coap_client_transports()

    assert not any(issubclass(w.category, SyntaxWarning) for w in recorded)
    assert transports == ["tinydtls", "udp6"]


async def test_explicit_env_override_without_tinydtls_skips_preload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit AIOCOAP_CLIENT_TRANSPORT without tinydtls does not import tinydtls."""
    monkeypatch.setenv("AIOCOAP_CLIENT_TRANSPORT", "simple6")
    imported: list[str] = []
    monkeypatch.setattr(client_module.importlib, "import_module", imported.append)

    transports = await client_module._async_get_coap_client_transports()

    assert imported == []
    assert transports == ["simple6"]


async def test_explicit_env_override_handles_tinydtls_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Import errors when preloading tinydtls do not block transport resolution."""
    monkeypatch.setenv("AIOCOAP_CLIENT_TRANSPORT", "tinydtls:udp6")

    def _raising_import(name: str) -> None:
        raise ImportError("No module named tinydtls")

    monkeypatch.setattr(client_module.importlib, "import_module", _raising_import)

    assert await client_module._async_get_coap_client_transports() == ["tinydtls", "udp6"]


async def test_explicit_env_override_blank_falls_back_to_udp_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace/colon-only AIOCOAP_CLIENT_TRANSPORT falls back to UDP transport resolution."""
    monkeypatch.setenv("AIOCOAP_CLIENT_TRANSPORT", " : ")
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["simple6"])

    assert await client_module._async_get_coap_client_transports() == ["simple6"]


async def test_async_get_coap_client_transports_concurrent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent transport lookups safely reuse the lock-protected cache."""
    original_worker = client_module._prepare_aiocoap_transports_worker

    def _slow_worker(env: str | None) -> list[str]:
        import time

        time.sleep(0.01)
        return original_worker(env)

    monkeypatch.setattr(client_module, "_prepare_aiocoap_transports_worker", _slow_worker)
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["udp6"])

    results = await asyncio.gather(
        client_module._async_get_coap_client_transports(),
        client_module._async_get_coap_client_transports(),
    )
    assert results == [["udp6"], ["udp6"]]


@pytest.mark.parametrize(
    "error",
    [
        TypeError(
            "Can't instantiate abstract class TCPClient without an implementation "
            "for abstract method 'fill_or_recognize_remote'"
        ),
        AttributeError("type object 'MessageInterfaceUDP6' has no attribute 'create_client_transport_endpoint'"),
    ],
)
async def test_async_create_client_falls_back_to_simple6_on_transport_incompatibility(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """Fall back to simple6 when the preferred transport hits an aiocoap compatibility error (#265)."""
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["udp6"])
    client = MagicMock()
    create = AsyncMock(side_effect=[error, client])

    result = await async_create_client("1.2.3.4", create_client=create)

    assert result is client
    assert create.await_args_list == [
        call("1.2.3.4", transports=["udp6"]),
        call("1.2.3.4", transports=["simple6"]),
    ]


async def test_async_create_client_propagates_error_when_already_using_simple6(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not retry infinitely when simple6 itself fails with TypeError/AttributeError."""
    monkeypatch.setattr(client_module, "_resolve_udp_transports", lambda: ["simple6"])
    create = AsyncMock(side_effect=TypeError("unexpected transport error"))

    with pytest.raises(TypeError, match="unexpected transport error"):
        await async_create_client("1.2.3.4", create_client=create)

    create.assert_awaited_once_with("1.2.3.4", transports=["simple6"])
