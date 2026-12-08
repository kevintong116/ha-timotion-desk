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
        on_write=None,
    ) -> None:
        self.on_disconnected = on_disconnected
        self.fail_notify = fail_notify
        self.notify_reply = notify_reply
        self.on_write = on_write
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
        frame = bytes(data)
        self.writes.append(frame)
        if self.on_write is not None and self._notify_cb is not None:
            for reply in self.on_write(frame, self):
                self._notify_cb(None, bytearray(reply))
            return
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

    from enum import IntFlag, StrEnum

    class FakeCoverEntityFeature(IntFlag):
        OPEN = 1
        CLOSE = 2
        SET_POSITION = 4
        STOP = 8

    class FakeCoverEntity:
        def async_write_ha_state(self) -> None:
            pass

        def async_on_remove(self, func) -> None:
            pass

    ha_cover = types.ModuleType("homeassistant.components.cover")
    ha_cover.ATTR_POSITION = "position"
    ha_cover.CoverEntity = FakeCoverEntity
    ha_cover.CoverEntityFeature = FakeCoverEntityFeature
    ha_comp.cover = ha_cover

    ha_ce = types.ModuleType("homeassistant.config_entries")

    class FakeConfigEntry:
        __class_getitem__ = classmethod(lambda cls, _item: cls)

    ha_ce.ConfigEntry = FakeConfigEntry

    class FakePlatform(StrEnum):
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        COVER = "cover"
        NUMBER = "number"
        SELECT = "select"
        SENSOR = "sensor"

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.CONF_ADDRESS = "address"
    ha_const.Platform = FakePlatform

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

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_dr.CONNECTION_BLUETOOTH = "bluetooth"
    ha_dr.DeviceInfo = lambda **kwargs: dict(kwargs)

    ha_entity = types.ModuleType("homeassistant.helpers.entity")

    class FakeEntity:
        def async_write_ha_state(self) -> None:
            pass

        def async_on_remove(self, func) -> None:
            pass

    ha_entity.Entity = FakeEntity

    ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_ep.AddConfigEntryEntitiesCallback = object

    import importlib.util

    pkg_name = "timotion_desk_test_ha"
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        _PKG_DIR / "__init__.py",
        submodule_search_locations=[str(_PKG_DIR)],
    )
    assert spec is not None and spec.loader is not None
    pkg_mod = importlib.util.module_from_spec(spec)

    stubs = {
        "bleak": bleak_mod,
        "bleak.exc": bleak_exc,
        "bleak_retry_connector": bleak_retry,
        "homeassistant": ha_mod,
        "homeassistant.components": ha_comp,
        "homeassistant.components.bluetooth": ha_bt,
        "homeassistant.components.cover": ha_cover,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_dr,
        "homeassistant.helpers.entity": ha_entity,
        "homeassistant.helpers.entity_platform": ha_ep,
        pkg_name: pkg_mod,
    }

    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(pkg_mod)
        coord = importlib.import_module(f"{pkg_name}.coordinator")
        const = importlib.import_module(f"{pkg_name}.const")
        cover_mod = importlib.import_module(f"{pkg_name}.cover")

    for key in list(sys.modules):
        if key == pkg_name or key.startswith(f"{pkg_name}."):
            sys.modules.pop(key, None)

    return coord, const, cover_mod, bleak_retry, ha_bt, ha_cover, pkg_mod


# Real captured Protocol 2 Status 1 reply (70.9 cm idle) so wake retry exits immediately.
_P2_STATUS1_FRAME = bytes.fromhex("9d017000056402c5000000000020")


class CoordinatorReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        (
            self.coord,
            self.const,
            self.cover_mod,
            self.bleak_retry,
            self.ha_bt,
            self.ha_cover,
            self.pkg_mod,
        ) = _load_coordinator_with_stubs()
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


# Captured Protocol 2 Settings (66.0-131.0 cm) and Status 2 (66.4-110.4 cm).
_P2_SETTINGS_FRAME = bytes.fromhex("9d00351200040294051e04")
_P2_STATUS2_FRAME = bytes.fromhex("9d027000056402980450029802c4032b04512a")


def _p2_s1(height_cm: float, b4: int = 0x05, flags: int = 0x70) -> bytes:
    mm = round(height_cm * 10)
    body = bytes((0x9D, 0x01, flags, 0x00, b4, 0x64, mm >> 8, mm & 0xFF, 0, 0, 0, 0, 0))
    return body + bytes((sum(body[2:]) & 0x7F,))


def _p1_s(height_cm: int, status: int = 0x40) -> bytes:
    raw = height_cm + 256
    body = bytes((0x99, status, raw >> 8, raw & 0xFF))
    return body + bytes((sum(body) & 0x7F,))


class CoverAndMoveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        (
            self.coord,
            self.const,
            self.cover_mod,
            self.bleak_retry,
            self.ha_bt,
            self.ha_cover,
            self.pkg_mod,
        ) = _load_coordinator_with_stubs()
        self.coord.SEND_INTERVAL = 0.005
        self.hass = FakeHass(asyncio.get_running_loop())
        self.ble_device = object()
        self.ha_bt.async_register_callback = lambda *_a: (lambda: None)
        self.ha_bt.async_ble_device_from_address = lambda _h, _a, connectable=True: self.ble_device

    def _make_desk(self, *, keep_connected: bool = False):
        entry = FakeEntry(options={self.const.CONF_KEEP_CONNECTED: keep_connected})
        desk = self.coord.TimotionDesk(self.hass, entry)
        entry.runtime_data = desk
        return entry, desk

    def test_position_mapping_protocol1_and_protocol2(self) -> None:
        # Protocol 1 bounds: 65..130 cm, 1 cm resolution
        _, p1_desk = self._make_desk()
        p1_desk._proto.feed(_p1_s(65), 1.0)
        self.assertEqual(p1_desk.travel_bounds_cm, (65, 130))
        self.assertEqual(p1_desk.height_to_position(65), 0)
        self.assertEqual(p1_desk.height_to_position(130), 100)
        self.assertEqual(p1_desk.height_to_position(97.5), 50)
        self.assertEqual(p1_desk.position_to_height_cm(0), 65)
        self.assertEqual(p1_desk.position_to_height_cm(100), 130)
        self.assertEqual(p1_desk.position_to_height_cm(50), 98)

        # Protocol 2 factory-only bounds: 66.0..131.0 cm, 0.1 cm resolution
        _, p2_desk = self._make_desk()
        p2_desk._proto.feed(_P2_SETTINGS_FRAME, 1.0)
        self.assertEqual(p2_desk.travel_bounds_cm, (66.0, 131.0))
        self.assertEqual(p2_desk.position_to_height_cm(0), 66.0)
        self.assertEqual(p2_desk.position_to_height_cm(100), 131.0)

        # Protocol 2 soft limits override factory bounds: 66.4..110.4 cm, clamped
        p2_desk._proto.feed(_P2_STATUS2_FRAME, 1.1)
        self.assertEqual(p2_desk.travel_bounds_cm, (66.4, 110.4))
        self.assertEqual(p2_desk.height_to_position(66.4), 0)
        self.assertEqual(p2_desk.height_to_position(110.4), 100)
        self.assertEqual(p2_desk.height_to_position(88.4), 50)
        self.assertEqual(p2_desk.height_to_position(66.0), 0)
        self.assertEqual(p2_desk.height_to_position(110.5), 100)
        self.assertEqual(p2_desk.position_to_height_cm(0), 66.4)
        self.assertEqual(p2_desk.position_to_height_cm(100), 110.4)
        self.assertEqual(p2_desk.position_to_height_cm(50), 88.4)

        # Degenerate soft bounds (hi <= lo) fall back to hardware bounds
        p2_desk._proto.soft_min_cm = 100.0
        p2_desk._proto.soft_max_cm = 90.0
        self.assertEqual(p2_desk.travel_bounds_cm, (66.0, 131.0))

    async def test_cover_entity_metadata_and_state_properties(self) -> None:
        self.assertIn("cover", self.pkg_mod.PLATFORMS)
        entry, desk = self._make_desk()
        added = []
        await self.cover_mod.async_setup_entry(self.hass, entry, added.extend)
        self.assertEqual(len(added), 1)
        entity = added[0]

        self.assertIsNone(entity._attr_name)
        self.assertIsNone(entity._attr_translation_key)
        self.assertEqual(entity._attr_icon, "mdi:desk")
        self.assertEqual(entity._attr_unique_id, f"{entry.data['address']}_desk")
        features = self.ha_cover.CoverEntityFeature
        self.assertEqual(
            entity._attr_supported_features,
            features.OPEN | features.CLOSE | features.STOP | features.SET_POSITION,
        )

        # Unknown before status arrives
        self.assertIsNone(entity.current_cover_position)
        self.assertIsNone(entity.is_closed)
        self.assertIsNone(entity.is_opening)
        self.assertIsNone(entity.is_closing)

        # Idle at bottom soft limit -> 0%, is_closed=True
        desk._proto.feed(_P2_SETTINGS_FRAME, 1.0)
        desk._proto.feed(_P2_STATUS2_FRAME, 1.0)
        desk._proto.feed(_p2_s1(66.4, 0x05), 1.1)
        self.assertEqual(entity.current_cover_position, 0)
        self.assertTrue(entity.is_closed)
        self.assertFalse(entity.is_opening)
        self.assertFalse(entity.is_closing)

        # Moving UP at midpoint -> ~50%, is_closed=False, is_opening=True
        desk._proto.feed(_p2_s1(88.4, 0x15), 1.2)
        self.assertEqual(entity.current_cover_position, 50)
        self.assertFalse(entity.is_closed)
        self.assertTrue(entity.is_opening)
        self.assertFalse(entity.is_closing)

        # Moving DOWN -> is_closing=True
        desk._proto.feed(_p2_s1(87.0, 0x25), 1.3)
        self.assertFalse(entity.is_opening)
        self.assertTrue(entity.is_closing)

        # Reset mode clears height -> position and is_closed become None
        desk._proto.feed(bytes.fromhex("990301ff1c"), 1.4)
        self.assertIsNone(entity.current_cover_position)
        self.assertIsNone(entity.is_closed)

    async def test_open_cover_dedups_repeated_calls_and_stops_cleanly(self) -> None:
        up_writes = 0
        height = 80.0
        clients: list[FakeBleakClient] = []

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal up_writes, height
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1(height, 0x05)]
            if frame == bytes.fromhex("dd00710000000576"):
                up_writes += 1
                height = min(110.4, round(height + 0.3, 1))
                return [_p2_s1(height, 0x15)]
            if frame in (
                bytes.fromhex("dd00f00000000575"),
                bytes.fromhex("dd00700000000575"),
            ):
                return [_p2_s1(height, 0x05)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        cover = self.cover_mod.DeskCover(desk)

        open_task = asyncio.create_task(cover.async_open_cover())
        while up_writes < 3:
            await asyncio.sleep(0.002)

        # Repeated open_cover calls while already moving UP (e.g. hold-to-move card)
        # must return without interrupting or queuing another move.
        before = len(clients[0].writes)
        await cover.async_open_cover()
        await cover.async_open_cover()
        after = len(clients[0].writes)
        self.assertNotIn(
            bytes.fromhex("dd00f00000000575"), clients[0].writes[before:after]
        )
        self.assertNotIn(
            bytes.fromhex("dd00700000000575"), clients[0].writes[before:after]
        )

        # Stop cover must wind down cleanly without starting a queued move
        await cover.async_stop_cover()
        await open_task
        self.assertEqual(
            clients[0].writes[-3:],
            [bytes.fromhex("dd00700000000575")] * 3,
        )
        self.assertFalse(desk._move_lock.locked())
        await desk.async_shutdown()

    async def test_close_cover_and_reverse_to_open(self) -> None:
        height = 90.0
        clients: list[FakeBleakClient] = []
        down_seen = asyncio.Event()
        up_seen = asyncio.Event()

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal height
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1(height, 0x05)]
            if frame == bytes.fromhex("dd00720000000577"):
                height = round(height - 0.3, 1)
                down_seen.set()
                return [_p2_s1(height, 0x25)]
            if frame == bytes.fromhex("dd00710000000576"):
                height = round(height + 0.3, 1)
                up_seen.set()
                return [_p2_s1(height, 0x15)]
            if frame in (
                bytes.fromhex("dd00f00000000575"),
                bytes.fromhex("dd00700000000575"),
            ):
                return [_p2_s1(height, 0x05)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        cover = self.cover_mod.DeskCover(desk)

        close_task = asyncio.create_task(cover.async_close_cover())
        await asyncio.wait_for(down_seen.wait(), timeout=1.0)

        # Calling open_cover while closing stops DOWN and transitions cleanly to UP
        open_task = asyncio.create_task(cover.async_open_cover())
        await asyncio.wait_for(up_seen.wait(), timeout=1.0)
        await close_task  # close_cover exited cleanly without raising abort
        await cover.async_stop_cover()
        await open_task

        writes = clients[0].writes
        down_idx = writes.index(bytes.fromhex("dd00720000000577"))
        stop_idx = writes.index(bytes.fromhex("dd00700000000575"), down_idx)
        up_idx = writes.index(bytes.fromhex("dd00710000000576"), stop_idx)
        self.assertLess(down_idx, stop_idx)
        self.assertLess(stop_idx, up_idx)
        await desk.async_shutdown()

    async def test_set_cover_position_resolves_bounds_after_connect_and_validates(self) -> None:
        height = 90.0
        target_writes: list[bytes] = []

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal height
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1(height, 0x05)]
            if frame[:3] == bytes.fromhex("dd0070") and frame[3] == 0x01:
                target_writes.append(frame)
                target_mm = (frame[4] << 8) | frame[5]
                height = round(target_mm / 10, 1)
                return [_p2_s1(height, 0x05)]
            if frame in (
                bytes.fromhex("dd00f00000000575"),
                bytes.fromhex("dd00700000000575"),
            ):
                return [_p2_s1(height, 0x05)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            return FakeBleakClient(on_disc, on_write=on_write)

        self.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=False)
        cover = self.cover_mod.DeskCover(desk)

        # Invalid percentages fail immediately with ServiceValidationError
        with self.assertRaises(self.coord.ServiceValidationError):
            await cover.async_set_cover_position(position=-1)
        with self.assertRaises(self.coord.ServiceValidationError):
            await cover.async_set_cover_position(position=101)

        # Starting disconnected (protocol=None): position=0 resolves after 9D 00/02
        # arrive (66.4 cm, NOT fallback 55.0 cm) and reaches DONE.
        await cover.async_set_cover_position(position=0)
        self.assertGreaterEqual(len(target_writes), 1)
        # 66.4 cm = 664 mm = 0x0298
        sent_mm = (target_writes[0][4] << 8) | target_writes[0][5]
        self.assertEqual(sent_mm, 664)
        await desk.async_shutdown()

    async def test_stop_while_waiting_for_first_status_returns_immediately(self) -> None:
        wake_sent = asyncio.Event()

        def on_write(frame: bytes, _client: FakeBleakClient):
            if frame == bytes.fromhex("dd01000000000000"):
                wake_sent.set()
            return []  # No status replies yet

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            return FakeBleakClient(on_disc, on_write=on_write)

        self.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        cover = self.cover_mod.DeskCover(desk)

        move_task = asyncio.create_task(cover.async_open_cover())
        await asyncio.wait_for(wake_sent.wait(), timeout=1.0)
        await cover.async_stop_cover()
        # Should return promptly without waiting FIRST_STATUS_TIMEOUT (3s) or raising
        await asyncio.wait_for(move_task, timeout=0.5)
        await desk.async_shutdown()


if __name__ == "__main__":
    unittest.main()
