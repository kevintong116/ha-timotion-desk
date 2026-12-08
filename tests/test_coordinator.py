"""Async coordinator tests for reconnect and reload behaviour (no HA install needed)."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

_PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "timotion_desk"


class FakeBleakError(Exception):
    """Stand-in for bleak.exc.BleakError."""


class FakeBleakClient:
    """Minimal BleakClient stand-in tracking notify/write/disconnect calls."""

    def __init__(
        self,
        on_disconnected,
        *,
        fail_notify: bool = False,
        notify_reply: bytes | None = None,
    ) -> None:
        self.on_disconnected = on_disconnected
        self.fail_notify = fail_notify
        self.notify_reply = notify_reply
        self.is_connected = True
        self.writes: list[bytes] = []
        self.disconnect_calls = 0
        self.notify_started = False
        self._notify_cb = None

    async def start_notify(self, _uuid: str, cb) -> None:
        if self.fail_notify:
            raise FakeBleakError("start_notify failed")
        self.notify_started = True
        self._notify_cb = cb

    async def write_gatt_char(self, _uuid: str, data: bytes, response: bool = False) -> None:
        self.writes.append(bytes(data))
        if self.notify_reply is not None and self._notify_cb is not None:
            self._notify_cb(None, bytearray(self.notify_reply))

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        was_connected = self.is_connected
        self.is_connected = False
        if was_connected and self.on_disconnected is not None:
            self.on_disconnected(self)


class _FakeConfigEntries:
    def async_update_entry(self, entry, *, data) -> None:
        entry.data = dict(data)


class FakeHass:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.config_entries = _FakeConfigEntries()


class FakeEntry:
    def __init__(
        self,
        *,
        address: str = "AA:BB:CC:DD:EE:FF",
        title: str = "stand UP- 9145",
        options: dict | None = None,
    ) -> None:
        self.data = {"address": address}
        self.title = title
        self.options = dict(options or {})
        self.tasks: list[asyncio.Task] = []

    def async_create_background_task(self, hass: FakeHass, coro, name: str) -> asyncio.Task:
        task = hass.loop.create_task(coro, name=name)
        self.tasks.append(task)
        return task


def _load_coordinator_with_stubs():
    """Import coordinator.py inside an isolated sys.modules stub context."""
    bleak_mod = types.ModuleType("bleak")
    bleak_mod.BleakClient = FakeBleakClient

    bleak_exc = types.ModuleType("bleak.exc")
    bleak_exc.BleakError = FakeBleakError

    bleak_retry = types.ModuleType("bleak_retry_connector")
    bleak_retry.BleakClientWithServiceCache = FakeBleakClient
    bleak_retry._impl = None

    async def _establish_wrapper(*args, **kwargs):
        return await bleak_retry._impl(*args, **kwargs)

    bleak_retry.establish_connection = _establish_wrapper

    ha_mod = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_bt = types.ModuleType("homeassistant.components.bluetooth")
    ha_bt.BluetoothCallbackMatcher = lambda **kwargs: kwargs
    ha_bt.BluetoothScanningMode = types.SimpleNamespace(ACTIVE="active")
    ha_bt.BluetoothServiceInfoBleak = object
    ha_bt.BluetoothChange = object
    ha_bt.async_register_callback = None
    ha_bt.async_ble_device_from_address = None
    ha_comp.bluetooth = ha_bt

    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.CONF_ADDRESS = "address"

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.CALLBACK_TYPE = object
    ha_core.HomeAssistant = object
    ha_core.callback = lambda fn: fn

    ha_exc = types.ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ServiceValidationError(HomeAssistantError):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError
    ha_exc.ServiceValidationError = ServiceValidationError

    pkg_name = "timotion_desk_test_ha"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(_PKG_DIR)]

    stubs = {
        "bleak": bleak_mod,
        "bleak.exc": bleak_exc,
        "bleak_retry_connector": bleak_retry,
        "homeassistant": ha_mod,
        "homeassistant.components": ha_comp,
        "homeassistant.components.bluetooth": ha_bt,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        pkg_name: pkg,
    }

    with patch.dict(sys.modules, stubs):
        coord = importlib.import_module(f"{pkg_name}.coordinator")
        const = importlib.import_module(f"{pkg_name}.const")

    for key in list(sys.modules):
        if key == pkg_name or key.startswith(f"{pkg_name}."):
            sys.modules.pop(key, None)

    return coord, const, bleak_retry, ha_bt


# Real captured Protocol 2 Status 1 reply (70.9 cm idle) so wake retry exits immediately.
_P2_STATUS1_FRAME = bytes.fromhex("9d017000056402c5000000000020")


class CoordinatorReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.coord, self.const, self.bleak_retry, self.ha_bt = _load_coordinator_with_stubs()
        self.coord.RECONNECT_INITIAL_SECONDS = 0.02
        self.coord.RECONNECT_MIN_SECONDS = 0.05
        self.hass = FakeHass(asyncio.get_running_loop())
        self.advert_cb = None
        self.advert_removed = False
        self.ble_device = None
        self.connect_calls = 0
        self.created_clients: list[FakeBleakClient] = []

        def register_cb(_hass, cb, _matcher, _mode):
            self.advert_cb = cb

            def _remove():
                self.advert_removed = True
                self.advert_cb = None

            return _remove

        self.ha_bt.async_register_callback = register_cb
        self.ha_bt.async_ble_device_from_address = lambda _h, _a, connectable=True: self.ble_device

    def _fire_advertisement(self) -> None:
        if self.advert_cb is not None:
            self.advert_cb(object(), object())

    async def test_reconnects_immediately_on_advert_after_missing_ble_device(self) -> None:
        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        # Set large cooldown so only the immediate _ble_missing reset can bypass it.
        self.coord.RECONNECT_INITIAL_SECONDS = 10.0

        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await asyncio.sleep(0.02)
        self.assertFalse(desk.connected)
        self.assertTrue(desk._ble_missing)
        self.assertEqual(self.connect_calls, 0)

        # Device begins advertising again after reload -> connects immediately.
        self.ble_device = object()
        self._fire_advertisement()
        await asyncio.sleep(0.02)

        self.assertTrue(desk.connected)
        self.assertEqual(self.connect_calls, 1)
        await desk.async_shutdown()

    async def test_timer_retries_when_no_further_advertisements_arrive(self) -> None:
        self.ble_device = object()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            if self.connect_calls == 1:
                raise FakeBleakError("previous connection still tearing down")
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await asyncio.sleep(0.005)
        self.assertFalse(desk.connected)
        self.assertEqual(self.connect_calls, 1)

        # Advertisement arrives during initial cooldown (ignored, no duplicate attempt),
        # and then no more advertisements arrive -> retry timer must connect anyway.
        self._fire_advertisement()
        await asyncio.sleep(0.05)

        self.assertTrue(desk.connected)
        self.assertEqual(self.connect_calls, 2)
        await desk.async_shutdown()

    async def test_partial_connect_failure_disconnects_client_and_retries(self) -> None:
        self.ble_device = object()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            client = FakeBleakClient(
                on_disc,
                fail_notify=(self.connect_calls == 1),
                notify_reply=_P2_STATUS1_FRAME,
            )
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await asyncio.sleep(0.06)

        self.assertEqual(len(self.created_clients), 2)
        self.assertEqual(self.created_clients[0].disconnect_calls, 1)
        self.assertTrue(desk.connected)
        await desk.async_shutdown()

    async def test_shutdown_during_inflight_connect_cancels_and_never_leaks(self) -> None:
        self.ble_device = object()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            entered.set()
            await release.wait()
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await entered.wait()

        # Reload unloads while establish_connection is suspended.
        await desk.async_shutdown()
        release.set()
        await asyncio.sleep(0.05)

        self.assertTrue(self.advert_removed)
        self.assertFalse(desk.connected)
        self.assertEqual(self.connect_calls, 1)
        self.assertEqual(self.created_clients, [])

    async def test_shutdown_after_establish_returns_disconnects_client(self) -> None:
        self.ble_device = object()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            # Simulate shutdown flipping _closed just as establish_connection completes.
            desk._closed = True
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await asyncio.sleep(0.03)

        self.assertFalse(desk.connected)
        self.assertEqual(len(self.created_clients), 1)
        self.assertEqual(self.created_clients[0].disconnect_calls, 1)
        await desk.async_shutdown()

    async def test_reconnects_after_disconnect_and_ignores_stale_callback(self) -> None:
        self.ble_device = object()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        desk = self.coord.TimotionDesk(self.hass, FakeEntry())
        await desk.async_start()
        await asyncio.sleep(0.02)
        self.assertTrue(desk.connected)
        if desk._connect_task is not None:
            await desk._connect_task
        client1 = self.created_clients[0]

        # Drop connection without any advertisements arriving -> timer reconnects.
        client1.is_connected = False
        client1.on_disconnected(client1)
        self.assertFalse(desk.connected)

        await asyncio.sleep(0.08)
        self.assertTrue(desk.connected)
        self.assertEqual(self.connect_calls, 2)
        client2 = self.created_clients[1]
        self.assertIs(desk._client, client2)

        # Late disconnect callback for the superseded client1 must be ignored.
        client1.on_disconnected(client1)
        self.assertTrue(desk.connected)
        self.assertIs(desk._client, client2)

        await desk.async_shutdown()
        self.assertEqual(client2.disconnect_calls, 1)

    async def test_keep_connected_false_never_auto_connects(self) -> None:
        self.ble_device = object()

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            self.connect_calls += 1
            client = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            self.created_clients.append(client)
            return client

        self.bleak_retry._impl = establish
        entry = FakeEntry(options={self.const.CONF_KEEP_CONNECTED: False})
        desk = self.coord.TimotionDesk(self.hass, entry)
        await desk.async_start()
        self._fire_advertisement()
        await asyncio.sleep(0.06)
        self.assertEqual(self.connect_calls, 0)

        # Manual connect followed by disconnect must also not auto-reconnect.
        await desk._async_connect()
        self.assertTrue(desk.connected)
        self.assertEqual(self.connect_calls, 1)
        client1 = self.created_clients[0]
        client1.is_connected = False
        client1.on_disconnected(client1)
        await asyncio.sleep(0.08)
        self.assertEqual(self.connect_calls, 1)
        await desk.async_shutdown()


if __name__ == "__main__":
    unittest.main()
