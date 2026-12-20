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
        data: dict | None = None,
    ) -> None:
        self.data = {"address": address, **(data or {})}
        self.title = title
        self.options = dict(options or {})
        self.tasks: list[asyncio.Task] = []
        self.unload_callbacks: list = []

    def async_create_background_task(self, hass: FakeHass, coro, name: str) -> asyncio.Task:
        task = hass.loop.create_task(coro, name=name)
        self.tasks.append(task)
        return task

    def async_on_unload(self, cb) -> None:
        self.unload_callbacks.append(cb)


def _load_coordinator_with_stubs():
    """Import coordinator & platforms inside an isolated sys.modules stub context."""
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

    class FakeBaseEntity:
        def async_write_ha_state(self) -> None:
            pass

        def async_on_remove(self, func) -> None:
            pass

    ha_cover = types.ModuleType("homeassistant.components.cover")
    ha_cover.ATTR_POSITION = "position"
    ha_cover.CoverEntity = FakeBaseEntity
    ha_cover.CoverEntityFeature = FakeCoverEntityFeature
    ha_comp.cover = ha_cover

    ha_button = types.ModuleType("homeassistant.components.button")
    ha_button.ButtonEntity = FakeBaseEntity
    ha_comp.button = ha_button

    class FakeNumberDeviceClass(StrEnum):
        DISTANCE = "distance"

    class FakeNumberMode(StrEnum):
        BOX = "box"
        SLIDER = "slider"

    ha_number = types.ModuleType("homeassistant.components.number")
    ha_number.NumberDeviceClass = FakeNumberDeviceClass
    ha_number.NumberEntity = FakeBaseEntity
    ha_number.NumberMode = FakeNumberMode
    ha_comp.number = ha_number

    class FakeSensorDeviceClass(StrEnum):
        DISTANCE = "distance"
        ENUM = "enum"

    class FakeSensorStateClass(StrEnum):
        MEASUREMENT = "measurement"

    ha_sensor = types.ModuleType("homeassistant.components.sensor")
    ha_sensor.SensorDeviceClass = FakeSensorDeviceClass
    ha_sensor.SensorEntity = FakeBaseEntity
    ha_sensor.SensorStateClass = FakeSensorStateClass
    ha_comp.sensor = ha_sensor

    class FakeBinarySensorDeviceClass(StrEnum):
        MOVING = "moving"
        PROBLEM = "problem"
        CONNECTIVITY = "connectivity"

    ha_bsensor = types.ModuleType("homeassistant.components.binary_sensor")
    ha_bsensor.BinarySensorDeviceClass = FakeBinarySensorDeviceClass
    ha_bsensor.BinarySensorEntity = FakeBaseEntity
    ha_comp.binary_sensor = ha_bsensor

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

    class FakeEntityCategory(StrEnum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    class FakeUnitOfLength(StrEnum):
        CENTIMETERS = "cm"

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.CONF_ADDRESS = "address"
    ha_const.Platform = FakePlatform
    ha_const.EntityCategory = FakeEntityCategory
    ha_const.UnitOfLength = FakeUnitOfLength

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
    ha_entity.Entity = FakeBaseEntity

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
        "homeassistant.components.binary_sensor": ha_bsensor,
        "homeassistant.components.button": ha_button,
        "homeassistant.components.cover": ha_cover,
        "homeassistant.components.number": ha_number,
        "homeassistant.components.sensor": ha_sensor,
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
        protocol_mod = importlib.import_module(f"{pkg_name}.protocol")
        button_mod = importlib.import_module(f"{pkg_name}.button")
        cover_mod = importlib.import_module(f"{pkg_name}.cover")
        number_mod = importlib.import_module(f"{pkg_name}.number")
        sensor_mod = importlib.import_module(f"{pkg_name}.sensor")
        binary_sensor_mod = importlib.import_module(f"{pkg_name}.binary_sensor")

    for key in list(sys.modules):
        if key == pkg_name or key.startswith(f"{pkg_name}."):
            sys.modules.pop(key, None)

    return types.SimpleNamespace(
        coord=coord,
        const=const,
        protocol=protocol_mod,
        button=button_mod,
        cover=cover_mod,
        number=number_mod,
        sensor=sensor_mod,
        binary_sensor=binary_sensor_mod,
        bleak_retry=bleak_retry,
        ha_bt=ha_bt,
        ha_cover=ha_cover,
        ha_number=ha_number,
        ha_const=ha_const,
        ha_sensor=ha_sensor,
        pkg=pkg_mod,
    )


# Real captured Protocol 2 Status 1 reply (70.9 cm idle) so wake retry exits immediately.
_P2_STATUS1_FRAME = bytes.fromhex("9d017000056402c5000000000020")


class CoordinatorReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        env = _load_coordinator_with_stubs()
        self.coord = env.coord
        self.const = env.const
        self.bleak_retry = env.bleak_retry
        self.ha_bt = env.ha_bt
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
        env = _load_coordinator_with_stubs()
        self.coord = env.coord
        self.const = env.const
        self.cover_mod = env.cover
        self.bleak_retry = env.bleak_retry
        self.ha_bt = env.ha_bt
        self.ha_cover = env.ha_cover
        self.pkg_mod = env.pkg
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


class DiagnosticEntitiesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.env = _load_coordinator_with_stubs()
        self.hass = FakeHass(asyncio.get_running_loop())

    def _make_desk(self, *, protocol: int | None = None):
        data = {self.env.const.CONF_PROTOCOL: protocol} if protocol is not None else None
        entry = FakeEntry(data=data)
        desk = self.env.coord.TimotionDesk(self.hass, entry)
        entry.runtime_data = desk
        return entry, desk

    @staticmethod
    def _by_key(entities) -> dict[str, object]:
        return {e._attr_translation_key: e for e in entities}

    async def test_protocol1_does_not_add_protocol2_diagnostic_entities(self) -> None:
        entry, desk = self._make_desk(protocol=int(self.env.protocol.Protocol.V1))
        sensors = []
        binary_sensors = []
        numbers = []
        await self.env.sensor.async_setup_entry(self.hass, entry, sensors.extend)
        await self.env.binary_sensor.async_setup_entry(
            self.hass, entry, binary_sensors.extend
        )
        await self.env.number.async_setup_entry(self.hass, entry, numbers.extend)
        self.assertEqual(set(self._by_key(sensors)), {"height", "state"})
        self.assertEqual(
            set(self._by_key(binary_sensors)), {"moving", "collision", "connected"}
        )
        self.assertEqual(set(self._by_key(numbers)), {"target_height"})

        # Even starting with protocol=None, detecting Protocol 1 must not add P2 entities
        entry2, desk2 = self._make_desk(protocol=None)
        sensors2 = []
        binary_sensors2 = []
        numbers2 = []
        await self.env.sensor.async_setup_entry(self.hass, entry2, sensors2.extend)
        await self.env.binary_sensor.async_setup_entry(
            self.hass, entry2, binary_sensors2.extend
        )
        await self.env.number.async_setup_entry(self.hass, entry2, numbers2.extend)
        desk2._on_notify(None, bytearray(bytes.fromhex("9940016f49")))
        self.assertEqual(set(self._by_key(sensors2)), {"height", "state"})
        self.assertEqual(
            set(self._by_key(binary_sensors2)), {"moving", "collision", "connected"}
        )
        self.assertEqual(set(self._by_key(numbers2)), {"target_height"})

    async def test_protocol2_registers_all_diagnostic_entities_immediately(self) -> None:
        entry, _ = self._make_desk(protocol=int(self.env.protocol.Protocol.V2))
        sensors = []
        binary_sensors = []
        numbers = []
        await self.env.sensor.async_setup_entry(self.hass, entry, sensors.extend)
        await self.env.binary_sensor.async_setup_entry(
            self.hass, entry, binary_sensors.extend
        )
        await self.env.number.async_setup_entry(self.hass, entry, numbers.extend)

        self.assertEqual(
            set(self._by_key(sensors)),
            {
                "height",
                "state",
                "min_height",
                "max_height",
                "error",
                "memory_1",
                "memory_2",
                "memory_3",
                "memory_4",
            },
        )
        self.assertEqual(
            set(self._by_key(binary_sensors)),
            {
                "moving",
                "collision",
                "connected",
                "handset_pressing",
                "lower_limit_reached",
                "upper_limit_reached",
            },
        )
        self.assertEqual(
            set(self._by_key(numbers)),
            {"target_height", "collision_sensitivity"},
        )

    async def test_dynamic_protocol2_detection_adds_entities_once_with_expected_values(self) -> None:
        entry, desk = self._make_desk(protocol=None)
        sensors = []
        binary_sensors = []
        numbers = []
        await self.env.sensor.async_setup_entry(self.hass, entry, sensors.extend)
        await self.env.binary_sensor.async_setup_entry(
            self.hass, entry, binary_sensors.extend
        )
        await self.env.number.async_setup_entry(self.hass, entry, numbers.extend)
        self.assertEqual(len(sensors), 2)
        self.assertEqual(len(binary_sensors), 3)
        self.assertEqual(len(numbers), 1)

        # Protocol 2 detected dynamically on 9D 02 notification
        desk._on_notify(None, bytearray(_P2_STATUS2_FRAME))
        self.assertEqual(len(sensors), 9)
        self.assertEqual(len(binary_sensors), 6)
        self.assertEqual(len(numbers), 2)

        # Further notifications must not register duplicates
        desk._on_notify(None, bytearray(_P2_STATUS1_FRAME))
        self.assertEqual(len(sensors), 9)
        self.assertEqual(len(binary_sensors), 6)
        self.assertEqual(len(numbers), 2)

        s_map = self._by_key(sensors)
        b_map = self._by_key(binary_sensors)
        n_map = self._by_key(numbers)
        addr = entry.data["address"]
        diag = self.env.ha_const.EntityCategory.DIAGNOSTIC
        config = self.env.ha_const.EntityCategory.CONFIG

        # Metadata checks for writable collision sensitivity slider
        sens = n_map["collision_sensitivity"]
        self.assertEqual(sens._attr_entity_category, config)
        self.assertEqual(sens._attr_unique_id, f"{addr}_collision_sensitivity")
        self.assertEqual(sens._attr_icon, "mdi:vibrate")
        self.assertEqual(sens._attr_mode, self.env.ha_number.NumberMode.SLIDER)
        self.assertEqual(sens._attr_native_min_value, 0)
        self.assertEqual(sens._attr_native_max_value, 9)
        self.assertEqual(sens._attr_native_step, 1)

        err = s_map["error"]
        self.assertEqual(err._attr_entity_category, diag)
        self.assertEqual(err._attr_unique_id, f"{addr}_error")
        self.assertEqual(err._attr_device_class, self.env.ha_sensor.SensorDeviceClass.ENUM)
        self.assertEqual(err._attr_options, list(self.env.protocol.P2_ERROR_STATES))

        for slot in range(1, 5):
            mem = s_map[f"memory_{slot}"]
            self.assertEqual(mem._attr_entity_category, diag)
            self.assertEqual(mem._attr_unique_id, f"{addr}_memory_{slot}")
            self.assertEqual(mem._attr_icon, f"mdi:numeric-{slot}-box-outline")
            self.assertEqual(mem._attr_device_class, self.env.ha_sensor.SensorDeviceClass.DISTANCE)
            self.assertEqual(
                mem._attr_native_unit_of_measurement, self.env.ha_const.UnitOfLength.CENTIMETERS
            )
            self.assertEqual(mem._attr_suggested_display_precision, 1)

        # Metadata checks for diagnostic binary sensors (no device_class -> On/Off)
        for key, icon in (
            ("handset_pressing", "mdi:gesture-tap-button"),
            ("lower_limit_reached", "mdi:arrow-collapse-down"),
            ("upper_limit_reached", "mdi:arrow-collapse-up"),
        ):
            bs = b_map[key]
            self.assertEqual(bs._attr_entity_category, diag)
            self.assertEqual(bs._attr_unique_id, f"{addr}_{key}")
            self.assertEqual(bs._attr_icon, icon)
            self.assertFalse(hasattr(bs, "_attr_device_class"))

        # Live values right after _P2_STATUS2_FRAME + _P2_STATUS1_FRAME
        self.assertEqual(sens.native_value, 5)
        self.assertEqual(err.native_value, "ok")
        self.assertEqual(err.icon, "mdi:check-circle")
        self.assertEqual(
            [s_map[f"memory_{i}"].native_value for i in range(1, 5)],
            [66.4, 70.8, 81.1, 110.5],
        )
        self.assertFalse(b_map["handset_pressing"].is_on)
        self.assertFalse(b_map["lower_limit_reached"].is_on)
        self.assertFalse(b_map["upper_limit_reached"].is_on)

        # Overheat + upper limit + handset pressing + sensitivity=2 on 9D 01
        s1_err_body = bytes.fromhex("9d017020426404500200000000")
        desk._on_notify(
            None, bytearray(s1_err_body + bytes((sum(s1_err_body[2:]) & 0x7F,)))
        )
        self.assertEqual(sens.native_value, 2)
        self.assertEqual(err.native_value, "overheat")
        self.assertEqual(err.icon, "mdi:alert-circle")
        self.assertTrue(b_map["handset_pressing"].is_on)
        self.assertTrue(b_map["upper_limit_reached"].is_on)
        self.assertFalse(b_map["lower_limit_reached"].is_on)

        # Lower limit reached + error cleared + unset M2/M4 on 9D 02
        s2_low_body = bytes.fromhex("9d02704005640298045002980000032b0000")
        desk._on_notify(
            None, bytearray(s2_low_body + bytes((sum(s2_low_body[2:]) & 0x7F,)))
        )
        self.assertEqual(sens.native_value, 5)
        self.assertEqual(err.native_value, "ok")
        self.assertEqual(err.icon, "mdi:check-circle")
        self.assertFalse(b_map["handset_pressing"].is_on)
        self.assertFalse(b_map["upper_limit_reached"].is_on)
        self.assertTrue(b_map["lower_limit_reached"].is_on)
        self.assertEqual(
            [s_map[f"memory_{i}"].native_value for i in range(1, 5)],
            [66.4, None, 81.1, None],
        )

    async def test_overshoot_expansion_and_limit_sync_updates_entities(self) -> None:
        entry, desk = self._make_desk(protocol=int(self.env.protocol.Protocol.V2))
        sensors = []
        await self.env.sensor.async_setup_entry(self.hass, entry, sensors.extend)
        s_map = self._by_key(sensors)
        cover = self.env.cover.DeskCover(desk)

        dispatches = 0

        def on_dispatch() -> None:
            nonlocal dispatches
            dispatches += 1

        desk.async_add_listener(on_dispatch)

        desk._on_notify(None, bytearray(_P2_SETTINGS_FRAME))  # factory 66.0..131.0
        desk._on_notify(None, bytearray(_P2_STATUS2_FRAME))  # soft 66.4..110.4
        dispatches = 0

        # Desk overshoots 110.4 -> 110.6: Height stays raw 110.6, MaxHeightSensor expands to 110.6
        desk._on_notify(None, bytearray(_p2_s1(110.6)))
        self.assertEqual(dispatches, 1)
        self.assertEqual(s_map["height"].native_value, 110.6)
        self.assertEqual(s_map["max_height"].native_value, 110.6)
        self.assertEqual(desk.travel_bounds_cm, (66.4, 110.6))
        self.assertEqual(cover.current_cover_position, 100)

        # Re-sending identical 9D 02 keeps expanded bound without extra dispatch
        dispatches = 0
        desk._on_notify(None, bytearray(_P2_STATUS2_FRAME))
        self.assertEqual(dispatches, 0)
        self.assertEqual(s_map["max_height"].native_value, 110.6)

        # Raising upper soft limit to 120.0 (1200 mm = 0x04B0) syncs MaxHeightSensor and Cover %
        s2_120_body = bytes.fromhex("9d0270000564029804b0029802c4032b0451")
        s2_120 = s2_120_body + bytes((sum(s2_120_body[2:]) & 0x7F,))
        desk._on_notify(None, bytearray(s2_120))
        self.assertEqual(dispatches, 1)
        self.assertEqual(s_map["max_height"].native_value, 120.0)
        self.assertEqual(desk.travel_bounds_cm, (66.4, 120.0))
        self.assertEqual(cover.current_cover_position, 82)

        # Lowering height to 80.0 and soft limit to 105.0 (1050 mm = 0x041A) syncs immediately
        desk._on_notify(None, bytearray(_p2_s1(80.0)))
        dispatches = 0
        s2_105_body = bytes.fromhex("9d02700005640298041a029802c4032b0451")
        s2_105 = s2_105_body + bytes((sum(s2_105_body[2:]) & 0x7F,))
        desk._on_notify(None, bytearray(s2_105))
        self.assertEqual(dispatches, 1)
        self.assertEqual(s_map["max_height"].native_value, 105.0)
        self.assertEqual(desk.travel_bounds_cm, (66.4, 105.0))

        # Clearing upper-limit flag (0x60) reverts MaxHeightSensor to factory max 131.0
        dispatches = 0
        s2_no_hi_body = bytes.fromhex("9d02600005640298041a029802c4032b0451")
        s2_no_hi = s2_no_hi_body + bytes((sum(s2_no_hi_body[2:]) & 0x7F,))
        desk._on_notify(None, bytearray(s2_no_hi))
        self.assertEqual(dispatches, 1)
        self.assertEqual(s_map["max_height"].native_value, 131.0)
        self.assertEqual(desk.travel_bounds_cm, (66.4, 131.0))


class HandsetOverrideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.env = _load_coordinator_with_stubs()
        self.env.coord.SEND_INTERVAL = 0.02
        self.hass = FakeHass(asyncio.get_running_loop())
        self.ble_device = object()
        self.env.ha_bt.async_register_callback = lambda *_a: (lambda: None)
        self.env.ha_bt.async_ble_device_from_address = (
            lambda _h, _a, connectable=True: self.ble_device
        )

    def _make_desk(self, *, keep_connected: bool = True):
        entry = FakeEntry(options={self.env.const.CONF_KEEP_CONNECTED: keep_connected})
        desk = self.env.coord.TimotionDesk(self.hass, entry)
        entry.runtime_data = desk
        return entry, desk

    async def test_manual_handset_control_when_idle_never_sends_stop(self) -> None:
        clients: list[FakeBleakClient] = []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, notify_reply=_P2_STATUS1_FRAME)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        await desk._async_connect()
        client = clients[0]
        client.writes.clear()

        # User holds UP then DOWN directly on the physical handset while HA is idle.
        for b4, h in ((0x55, 72.0), (0x55, 74.5), (0x65, 73.0), (0x65, 71.0)):
            desk._on_notify(None, bytearray(_p2_s1(h, b4=b4)))
            await asyncio.sleep(0.005)

        self.assertEqual(client.writes, [])
        self.assertTrue(desk.handset_pressing)
        self.assertFalse(desk._ha_driving)
        await desk.async_shutdown()

    async def test_handset_tap_during_ha_move_stops_immediately_and_frees_subsequent_manual_use(
        self,
    ) -> None:
        clients: list[FakeBleakClient] = []
        up_writes = 0
        height = 80.0

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal up_writes, height
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1(height, 0x05)]
            if frame == bytes.fromhex("dd00710000000576"):
                up_writes += 1
                height = round(height + 0.3, 1)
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

        self.env.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        cover = self.env.cover.DeskCover(desk)

        move_task = asyncio.create_task(cover.async_open_cover())
        while up_writes < 2:
            await asyncio.sleep(0.002)

        # Inject a brief handset tap followed immediately by release before the next loop tick.
        desk._on_notify(None, bytearray(_p2_s1(height, b4=0x55)))
        desk._on_notify(None, bytearray(_p2_s1(height, b4=0x15)))

        with self.assertRaises(self.env.coord.HomeAssistantError) as ctx:
            await move_task
        self.assertIn("handset button pressed", str(ctx.exception))
        self.assertFalse(desk._ha_driving)
        self.assertFalse(desk._handset_interrupted)
        self.assertFalse(desk._move_lock.locked())

        client = clients[0]
        self.assertEqual(
            client.writes[-3:], [bytes.fromhex("dd00700000000575")] * 3
        )

        # Continuing to operate the handset manually afterwards must never emit stop frames.
        writes_before = len(client.writes)
        desk._on_notify(None, bytearray(_p2_s1(height - 0.5, b4=0x65)))
        await asyncio.sleep(0.01)
        self.assertEqual(len(client.writes), writes_before)
        await desk.async_shutdown()

    async def test_ha_move_while_handset_held_aborts_without_sending_stop_or_move(self) -> None:
        clients: list[FakeBleakClient] = []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, notify_reply=_p2_s1(80.0, b4=0x55))
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        _, desk = self._make_desk(keep_connected=True)
        await desk._async_connect()
        desk._on_notify(None, bytearray(_P2_SETTINGS_FRAME))
        desk._on_notify(None, bytearray(_p2_s1(80.0, b4=0x55)))  # handset currently pressed
        client = clients[0]
        client.writes.clear()

        for call in (desk.async_move_up, lambda: desk.async_move_to(90.0)):
            with self.assertRaises(self.env.coord.HomeAssistantError) as ctx:
                await call()
            self.assertIn("handset button pressed", str(ctx.exception))

        self.assertEqual(client.writes, [])
        self.assertFalse(desk._ha_driving)
        self.assertFalse(desk._move_lock.locked())
        await desk.async_shutdown()


def _p2_s1_err(
    height_cm: float, b4: int = 0x05, *, err: int = 0, flags: int = 0x70
) -> bytes:
    mm = round(height_cm * 10)
    body = bytes((0x9D, 0x01, flags, 0x00, b4, 0x64, mm >> 8, mm & 0xFF, err, 0, 0, 0, 0))
    return body + bytes((sum(body[2:]) & 0x7F,))


class ResetButtonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.env = _load_coordinator_with_stubs()
        self.env.coord.SEND_INTERVAL = 0.01
        # Patch RESET_IDLE_CONFIRM_SECONDS on the MoveSupervisor's module globals.
        self.env.coord.MoveSupervisor.__init__.__globals__["RESET_IDLE_CONFIRM_SECONDS"] = 0.03
        self.hass = FakeHass(asyncio.get_running_loop())
        self.ble_device = object()
        self.env.ha_bt.async_register_callback = lambda *_a: (lambda: None)
        self.env.ha_bt.async_ble_device_from_address = (
            lambda _h, _a, connectable=True: self.ble_device
        )

    def _make_desk(self, *, keep_connected: bool = True, protocol: int | None = None):
        data = {self.env.const.CONF_PROTOCOL: protocol} if protocol is not None else None
        entry = FakeEntry(
            data=data, options={self.env.const.CONF_KEEP_CONNECTED: keep_connected}
        )
        desk = self.env.coord.TimotionDesk(self.hass, entry)
        entry.runtime_data = desk
        return entry, desk

    async def test_reset_button_enabled_by_default_as_config_entity(self) -> None:
        entry, _ = self._make_desk(protocol=int(self.env.protocol.Protocol.V2))
        buttons = []
        await self.env.button.async_setup_entry(self.hass, entry, buttons.extend)
        self.assertEqual(len(buttons), 1)
        btn = buttons[0]
        self.assertEqual(btn._attr_translation_key, "reset")
        self.assertEqual(btn._attr_unique_id, f"{entry.data['address']}_reset")
        self.assertEqual(btn._attr_entity_category, self.env.ha_const.EntityCategory.CONFIG)
        self.assertEqual(btn._attr_icon, "mdi:restart")
        self.assertTrue(getattr(btn, "_attr_entity_registry_enabled_default", True))

    async def test_reset_button_protocol2_flow_and_post_reset_height_refresh(self) -> None:
        clients: list[FakeBleakClient] = []
        reset_writes = 0
        reset_done = False

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal reset_writes, reset_done
            if frame == bytes.fromhex("dd01000000000000"):
                if reset_done:
                    return [_p2_s1_err(66.0, 0x05)]
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1_err(85.0, 0x05)]
            if frame == bytes.fromhex("dd00730000000578"):
                reset_writes += 1
                if reset_writes <= 2:
                    return [_p2_s1_err(85.0, 0x05)]
                if reset_writes <= 5:
                    return [_p2_s1_err(75.0, 0x25, err=0x01)]
                reset_done = True
                return [_P2_STATUS2_FRAME]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        entry, desk = self._make_desk(keep_connected=True)
        buttons = []
        await self.env.button.async_setup_entry(self.hass, entry, buttons.extend)

        await buttons[0].async_press()

        writes = clients[0].writes
        self.assertGreaterEqual(reset_writes, 6)
        self.assertEqual(writes[-4:-1], [bytes.fromhex("dd00700000000575")] * 3)
        self.assertEqual(writes[-1], bytes.fromhex("dd01000000000000"))
        assert desk.status is not None
        self.assertEqual(desk.status.height_cm, 66.0)
        self.assertFalse(desk.status.reset_mode)
        await desk.async_shutdown()

    async def test_reset_starting_already_in_e00_succeeds(self) -> None:
        reset_writes = 0
        reset_done = False

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal reset_writes, reset_done
            if frame == bytes.fromhex("dd01000000000000"):
                if reset_done:
                    return [_p2_s1_err(66.0, 0x05)]
                return [_P2_SETTINGS_FRAME, _p2_s1_err(0.0, 0x05, err=0x01)]
            if frame == bytes.fromhex("dd00730000000578"):
                reset_writes += 1
                if reset_writes <= 3:
                    return [_p2_s1_err(0.0, 0x25, err=0x01)]
                reset_done = True
                return [_p2_s1_err(66.0, 0x05)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            return FakeBleakClient(on_disc, on_write=on_write)

        self.env.bleak_retry._impl = establish
        entry, desk = self._make_desk(keep_connected=True)
        buttons = []
        await self.env.button.async_setup_entry(self.hass, entry, buttons.extend)

        await buttons[0].async_press()

        self.assertGreaterEqual(reset_writes, 4)
        assert desk.status is not None
        self.assertEqual(desk.status.height_cm, 66.0)
        self.assertFalse(desk.status.reset_mode)
        await desk.async_shutdown()

    async def test_reset_double_press_is_deduplicated(self) -> None:
        clients: list[FakeBleakClient] = []
        reset_started = asyncio.Event()
        release_reset = asyncio.Event()

        def on_write(frame: bytes, _client: FakeBleakClient):
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1_err(85.0, 0x05)]
            if frame == bytes.fromhex("dd00730000000578"):
                reset_started.set()
                if release_reset.is_set():
                    return [_p2_s1_err(66.0, 0x05)]
                return [_p2_s1_err(75.0, 0x25, err=0x01)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        entry, desk = self._make_desk(keep_connected=True)
        buttons = []
        await self.env.button.async_setup_entry(self.hass, entry, buttons.extend)

        first = asyncio.create_task(buttons[0].async_press())
        await asyncio.wait_for(reset_started.wait(), timeout=1.0)

        before = len(clients[0].writes)
        await buttons[0].async_press()  # must return immediately without stopping
        after = len(clients[0].writes)
        self.assertNotIn(
            bytes.fromhex("dd00700000000575"), clients[0].writes[before:after]
        )

        release_reset.set()
        await first
        await desk.async_shutdown()

    async def test_cover_stop_and_handset_press_abort_active_reset(self) -> None:
        clients: list[FakeBleakClient] = []
        reset_started = asyncio.Event()

        def on_write(frame: bytes, _client: FakeBleakClient):
            if frame == bytes.fromhex("dd01000000000000"):
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1_err(85.0, 0x05)]
            if frame == bytes.fromhex("dd00730000000578"):
                reset_started.set()
                return [_p2_s1_err(75.0, 0x25, err=0x01)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        entry, desk = self._make_desk(keep_connected=True)
        buttons = []
        await self.env.button.async_setup_entry(self.hass, entry, buttons.extend)
        cover = self.env.cover.DeskCover(desk)

        # Cover Stop winds down cleanly and sends post-reset query
        task1 = asyncio.create_task(buttons[0].async_press())
        await asyncio.wait_for(reset_started.wait(), timeout=1.0)
        await cover.async_stop_cover()
        await task1
        self.assertEqual(
            clients[0].writes[-4:-1], [bytes.fromhex("dd00700000000575")] * 3
        )
        self.assertEqual(clients[0].writes[-1], bytes.fromhex("dd01000000000000"))

        # Handset press aborts with error and does NOT emit post-reset query
        reset_started.clear()
        task2 = asyncio.create_task(buttons[0].async_press())
        await asyncio.wait_for(reset_started.wait(), timeout=1.0)
        desk._on_notify(None, bytearray(_p2_s1_err(74.0, b4=0x65, err=0x01)))
        with self.assertRaises(self.env.coord.HomeAssistantError) as ctx:
            await task2
        self.assertIn("handset button pressed", str(ctx.exception))
        self.assertEqual(
            clients[0].writes[-3:], [bytes.fromhex("dd00700000000575")] * 3
        )
        await desk.async_shutdown()


class CollisionSensitivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.env = _load_coordinator_with_stubs()
        self.env.coord.SEND_INTERVAL = 0.01
        self.hass = FakeHass(asyncio.get_running_loop())
        self.ble_device = object()
        self.env.ha_bt.async_register_callback = lambda *_a: (lambda: None)
        self.env.ha_bt.async_ble_device_from_address = (
            lambda _h, _a, connectable=True: self.ble_device
        )

    def _make_desk(self, *, keep_connected: bool = False, protocol: int | None = None):
        data = {self.env.const.CONF_PROTOCOL: protocol} if protocol is not None else None
        entry = FakeEntry(
            data=data, options={self.env.const.CONF_KEEP_CONNECTED: keep_connected}
        )
        desk = self.env.coord.TimotionDesk(self.hass, entry)
        entry.runtime_data = desk
        return entry, desk

    async def test_set_sensitivity_connects_preserves_flags_and_ignores_stale_stop(
        self,
    ) -> None:
        clients: list[FakeBleakClient] = []
        current_sens = 5

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal current_sens
            if frame == bytes.fromhex("dd01000000000000"):
                return [
                    _P2_SETTINGS_FRAME,
                    _P2_STATUS2_FRAME,
                    _p2_s1(70.9, b4=current_sens),
                ]
            if frame[:6] == bytes.fromhex("dd0070000000"):
                current_sens = frame[6]
                return [_p2_s1(70.9, b4=current_sens)]
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        entry, desk = self._make_desk(
            keep_connected=False, protocol=int(self.env.protocol.Protocol.V2)
        )
        numbers = []
        await self.env.number.async_setup_entry(self.hass, entry, numbers.extend)
        sens = next(e for e in numbers if e._attr_translation_key == "collision_sensitivity")

        # Simulate a leftover _stop_requested from an earlier idle async_stop()
        desk._stop_requested.set()
        await sens.async_set_native_value(3.0)

        writes = clients[0].writes
        target_frame = bytes.fromhex("dd00700000000373")
        self.assertEqual(writes[0], bytes.fromhex("dd01000000000000"))
        self.assertEqual(writes.count(target_frame), 5)
        self.assertEqual(sens.native_value, 3)
        self.assertEqual(desk._proto.p2_sensitivity, 3)

        # Verify bounds 0 (off) and 9 (max)
        await sens.async_set_native_value(0.0)
        self.assertEqual(writes.count(bytes.fromhex("dd00700000000070")), 5)
        self.assertEqual(sens.native_value, 0)

        await sens.async_set_native_value(9.0)
        self.assertEqual(writes.count(bytes.fromhex("dd00700000000979")), 5)
        self.assertEqual(sens.native_value, 9)
        await desk.async_shutdown()

    async def test_set_sensitivity_validation_and_protocol1_rejection(self) -> None:
        connect_calls = 0

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            nonlocal connect_calls
            connect_calls += 1
            return FakeBleakClient(on_disc)

        self.env.bleak_retry._impl = establish
        _, p2_desk = self._make_desk(protocol=int(self.env.protocol.Protocol.V2))
        for bad in (-1, 10):
            with self.assertRaises(self.env.coord.ServiceValidationError):
                await p2_desk.async_set_collision_sensitivity(bad)

        _, p1_desk = self._make_desk(protocol=int(self.env.protocol.Protocol.V1))
        with self.assertRaises(self.env.coord.HomeAssistantError):
            await p1_desk.async_set_collision_sensitivity(5)

        self.assertEqual(connect_calls, 0)

    async def test_set_sensitivity_slow_echo_queries_desk_and_updates_state(self) -> None:
        clients: list[FakeBleakClient] = []
        target_written = 0

        def on_write(frame: bytes, _client: FakeBleakClient):
            nonlocal target_written
            if frame == bytes.fromhex("dd01000000000000"):
                level = 3 if target_written >= 5 else 5
                return [_P2_SETTINGS_FRAME, _P2_STATUS2_FRAME, _p2_s1(70.9, b4=level)]
            if frame == bytes.fromhex("dd00700000000373"):
                target_written += 1
                return []  # No immediate echo during the 5 writes
            return []

        async def establish(_cls, _dev, _name, on_disc, **_kw):
            c = FakeBleakClient(on_disc, on_write=on_write)
            clients.append(c)
            return c

        self.env.bleak_retry._impl = establish
        _, desk = self._make_desk(
            keep_connected=True, protocol=int(self.env.protocol.Protocol.V2)
        )
        await desk.async_set_collision_sensitivity(3)

        writes = clients[0].writes
        self.assertEqual(target_written, 5)
        last_target_idx = len(writes) - 1 - writes[::-1].index(
            bytes.fromhex("dd00700000000373")
        )
        self.assertIn(bytes.fromhex("dd01000000000000"), writes[last_target_idx + 1 :])
        self.assertEqual(desk.collision_sensitivity, 3)
        await desk.async_shutdown()


if __name__ == "__main__":
    unittest.main()
