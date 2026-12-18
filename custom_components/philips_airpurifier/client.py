"""Client helpers for Philips Air Purifier CoAP communication."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import os
from typing import Any
import warnings

from philips_airctrl import CoAPClient

_LOGGER = logging.getLogger(__name__)

# Delay before nudging, to let the observation register on the device.
_NUDGE_REGISTER_DELAY = 2.0
# Bound each control write, then wait for a push before retrying the nudge.
_NUDGE_WRITE_TIMEOUT = 5.0
_NUDGE_WAIT_TIMEOUT = 12.0
_NUDGE_ATTEMPTS = 2
_AIOCOAP_CLIENT_TRANSPORT_ENV = "AIOCOAP_CLIENT_TRANSPORT"
_aiocoap_transport_env_ready = False
_aiocoap_transport_env_lock = asyncio.Lock()


def _preload_aiocoap_client_transports(transports: str | None) -> None:
    """Preload aiocoap client transports in worker thread under a scoped warning filter.

    Upstream aiocoap's DTLSClientConnection._start() in tinydtls.py contains a
    'return' in a 'finally' block, which triggers a compile-time SyntaxWarning on
    Python 3.14+. philips-airctrl uses only coap:// (plain UDP CoAP), not DTLS
    (coaps://), but aiocoap pre-imports available client transports when
    initializing the client context. Later, DTLSClientConnection._start() imports
    DTLSSocket.

    Preloading tinydtls here under a scoped filter suppresses the warning without
    affecting transport availability or making DTLS usable. This workaround can
    be removed once upstream aiocoap releases a fix for DTLSClientConnection._start().
    Upstream reference: https://github.com/chrysn/aiocoap/issues
    Integration reference: https://github.com/ruaan-deysel/ha-philips-airpurifier/issues/127
    """
    if not transports or "tinydtls" not in transports.split(":"):
        return

    with contextlib.suppress(Exception):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=SyntaxWarning,
                message=r".*'return' in a 'finally' block.*",
                module=r".*aiocoap\.transports\.tinydtls.*",
            )
            importlib.import_module("aiocoap.transports.tinydtls")


def _resolve_aiocoap_client_transport_env() -> str | None:
    """Resolve aiocoap client transports as an env-var value."""
    with contextlib.suppress(Exception):
        # aiocoap does not ship stubs; keep this optional preload boundary dynamic.
        defaults_any: Any = importlib.import_module("aiocoap.defaults")
        raw_transports = defaults_any.get_default_clienttransports(use_env=True)
        transports = tuple(str(transport) for transport in raw_transports)
        if transports:
            return ":".join(transports)
    return None


def _prepare_aiocoap_transports_worker(existing_env: str | None) -> str | None:
    """Resolve and preload aiocoap client transports in a worker thread."""
    if existing_env is None:
        resolved = _resolve_aiocoap_client_transport_env()
        effective = resolved
    else:
        resolved = None
        effective = existing_env

    _preload_aiocoap_client_transports(effective)
    return resolved


async def _async_prepare_aiocoap_client_transport_env() -> None:
    """Prepare aiocoap transport defaults outside the event loop."""
    global _aiocoap_transport_env_ready

    if _aiocoap_transport_env_ready:
        return

    async with _aiocoap_transport_env_lock:
        if _aiocoap_transport_env_ready:
            return

        existing_env = os.environ.get(_AIOCOAP_CLIENT_TRANSPORT_ENV)
        resolved = await asyncio.to_thread(_prepare_aiocoap_transports_worker, existing_env)
        if existing_env is None and resolved:
            os.environ[_AIOCOAP_CLIENT_TRANSPORT_ENV] = resolved

        _aiocoap_transport_env_ready = True


async def async_create_client(
    host: str,
    timeout: float = 25,
    create_client: Any | None = None,
) -> CoAPClient:
    """Create a CoAP client for a host with timeout protection."""
    await _async_prepare_aiocoap_client_transport_env()
    creator = create_client or CoAPClient.create
    return await asyncio.wait_for(creator(host), timeout=timeout)


async def async_fetch_status(
    host: str,
    connect_timeout: float = 30,
    status_timeout: float = 30,
    create_client: Any | None = None,
) -> dict[str, Any]:
    """Fetch current status using a temporary CoAP client and shut it down.

    Uses ``observe=False`` (philips-airctrl >= 1.1.0) so this one-shot read does
    not leave a CoAP observation registered on the device.
    """
    client = await async_create_client(host, timeout=connect_timeout, create_client=create_client)
    try:
        status, _ = await asyncio.wait_for(client.get_status(observe=False), timeout=status_timeout)
        return status
    finally:
        with contextlib.suppress(Exception):
            await client.shutdown()


async def async_fetch_device_info(
    host: str,
    timeout: float = 15,
    create_client: Any | None = None,
) -> dict[str, Any]:
    """Fetch the plaintext ``sys/dev/info`` resource (model id, name, device id).

    ``CoAPClient.create(host, sync=False)`` skips the encrypted sync handshake,
    which is required for push-only firmware that never answers the
    ``sys/dev/status`` read, so this identifies a device whose status cannot be
    read directly.
    """
    await _async_prepare_aiocoap_client_transport_env()
    creator = create_client or CoAPClient.create
    client = await asyncio.wait_for(creator(host, sync=False), timeout=timeout)
    try:
        return await asyncio.wait_for(client.get_device_info(), timeout=timeout)
    finally:
        with contextlib.suppress(Exception):
            await client.shutdown()


async def async_open_client_with_nudge(
    host: str,
    nudge: list[tuple[str, Any]],
    connect_timeout: float = 30,
    status_timeout: float = 30,
    create_client: Any | None = None,
) -> tuple[dict[str, Any], CoAPClient]:
    """Connect, nudge for a push, and return the open client for handoff.

    Same observe-plus-nudge behaviour as :func:`async_fetch_status_with_nudge`,
    but leaves the CoAP client open so the coordinator can keep the session
    instead of opening a second connection (which times out on push-only
    firmware). On failure before a push, the client is shut down before the
    exception is raised.
    """
    _ = status_timeout  # bounded per-attempt by _NUDGE_WAIT_TIMEOUT below
    client = await async_create_client(host, timeout=connect_timeout, create_client=create_client)
    _LOGGER.debug("Nudge: client connected to %s, opening observation", host)
    result: dict[str, Any] = {}
    received = asyncio.Event()

    async def _watch() -> None:
        try:
            async for status in client.observe_status():
                result["status"] = status
                received.set()
                return
        except Exception as ex:  # noqa: BLE001 - observe stream may end with any CoAP/network error
            _LOGGER.debug("Nudge: observe stream for %s ended before a push: %s", host, ex)

    watch_task = asyncio.create_task(_watch())
    handoff = False
    try:
        # Let the observation register on the device before changing state.
        await asyncio.sleep(_NUDGE_REGISTER_DELAY)
        for attempt in range(1, _NUDGE_ATTEMPTS + 1):
            resting_write_acknowledged = False
            for nudge_key, value in nudge:
                key = nudge_key.partition("#")[0]
                try:
                    async with asyncio.timeout(_NUDGE_WRITE_TIMEOUT):
                        acknowledged = await client.set_control_value(key, value)
                    resting_write_acknowledged = acknowledged is True
                except Exception as ex:  # noqa: BLE001 - control write may fail with any CoAP/network error
                    resting_write_acknowledged = False
                    _LOGGER.debug(
                        "Nudge: write %s=%s failed on attempt %d for %s (%s: %s)",
                        key,
                        value,
                        attempt,
                        host,
                        type(ex).__name__,
                        ex,
                    )
            _LOGGER.debug("Nudge: attempt %d/%d sent to %s, awaiting push", attempt, _NUDGE_ATTEMPTS, host)
            if not received.is_set() and not watch_task.done():
                wait_task = asyncio.create_task(received.wait())
                try:
                    await asyncio.wait(
                        {wait_task, watch_task},
                        timeout=_NUDGE_WAIT_TIMEOUT,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    wait_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await wait_task
            if received.is_set():
                _LOGGER.debug("Nudge: push received from %s on attempt %d", host, attempt)
                if resting_write_acknowledged:
                    key, value = nudge[-1]
                    status = {**result["status"], key.partition("#")[0]: value}
                else:
                    status = result["status"]
                handoff = True
                return status, client
            if watch_task.done():
                _LOGGER.debug(
                    "Nudge: observation for %s ended without a push on attempt %d/%d",
                    host,
                    attempt,
                    _NUDGE_ATTEMPTS,
                )
                if attempt < _NUDGE_ATTEMPTS:
                    watch_task = asyncio.create_task(_watch())
                    await asyncio.sleep(_NUDGE_REGISTER_DELAY)
                    continue
                break
            _LOGGER.debug("Nudge: no push from %s after attempt %d/%d", host, attempt, _NUDGE_ATTEMPTS)
        msg = f"no status push from {host} after {_NUDGE_ATTEMPTS} nudge attempts"
        raise TimeoutError(msg)
    finally:
        watch_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch_task
        if not handoff:
            with contextlib.suppress(Exception):
                await client.shutdown()


async def async_fetch_status_with_nudge(
    host: str,
    nudge: list[tuple[str, Any]],
    connect_timeout: float = 30,
    status_timeout: float = 30,
    create_client: Any | None = None,
) -> dict[str, Any]:
    """Fetch status from a device that only pushes on a real state change.

    Some firmwares never answer a status read; they only push the status
    resource to observers when the device state changes. This opens an
    observation and sends ``nudge`` control writes on the *same* CoAP client to
    force the first push. Each write has its own deadline. If the client
    acknowledges the final write, the returned snapshot reflects that restored
    value under the bare status key, even if the first push was transient.

    A single client is used for both the observation and the nudge writes:
    these firmwares appear to serve only one CoAP client, so a second
    connection would evict the observer and the push would never arrive. The
    observe GET and the encrypted control POST are independent requests on the
    one shared context, so they coexist safely.

    The CoAP client is always shut down before this function returns.
    """
    client: CoAPClient | None = None
    try:
        status, client = await async_open_client_with_nudge(
            host,
            nudge,
            connect_timeout=connect_timeout,
            status_timeout=status_timeout,
            create_client=create_client,
        )
        return status
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                await client.shutdown()
