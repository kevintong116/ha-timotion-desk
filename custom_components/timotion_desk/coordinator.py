"""Bluetooth connection and command handling for one desk."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from time import monotonic

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import (
    CONF_KEEP_CONNECTED,
    CONF_PRESET_HEIGHT,
    CONF_PRESET_NAME,
    CONF_PRESETS,
    CONF_PROTOCOL,
    DEFAULT_KEEP_CONNECTED,
    IDLE_DISCONNECT_SECONDS,
    RECONNECT_INITIAL_SECONDS,
    RECONNECT_MIN_SECONDS,
)
from .motion import SEND_INTERVAL, MoveKind, MoveSupervisor, Outcome
from .protocol import (
    HEIGHT_MAX_CM,
    HEIGHT_MIN_CM,
    NOTIFY_CHAR_UUID,
    P2_HEIGHT_MAX_CM,
    P2_HEIGHT_MIN_CM,
    P2_SENSITIVITY_MAX,
    P2_SENSITIVITY_MIN,
    P2_VERSION_21,
    STOP_FRAME,
    WRITE_CHAR_UUID,
    DeskStatus,
    Protocol,
    ProtocolState,
    valid_height,
    valid_p2_sensitivity,
)

_LOGGER = logging.getLogger(__name__)

BLE_ERRORS = (BleakError, TimeoutError, OSError)
FIRST_STATUS_TIMEOUT = 3.0
P2_SETTING_WRITE_COUNT = 5
P2_SETTING_CONFIRM_STEPS = 5


@dataclass(frozen=True, slots=True)
class Preset:
    """A named height."""

    name: str
    height: float


def _initial_protocol(entry: ConfigEntry) -> Protocol | None:
    raw = entry.data.get(CONF_PROTOCOL)
    if raw in (Protocol.V1, Protocol.V2):
        return Protocol(raw)
    return None


class TimotionDesk:
    """One desk: connection, last known status, and movement commands."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.address: str = entry.data[CONF_ADDRESS]
        self.name: str = entry.title
        self._proto = ProtocolState(_initial_protocol(entry))
        self.connected = False
        self._closed = False  # set on unload: never reconnect after that
        self.target_cm: float | None = None  # set while a move is running

        self._client: BleakClient | None = None
        self._listeners: set[CALLBACK_TYPE] = set()
        self._protocol_listeners: set[CALLBACK_TYPE] = set()
        self._connect_lock = asyncio.Lock()
        self._move_lock = asyncio.Lock()
        self._active_move_kind: MoveKind | None = None
        self._ha_driving = False
        self._handset_interrupted = False
        self._stop_requested = asyncio.Event()
        self._last_attempt: float | None = None
        self._has_connected = False
        self._ble_missing = False
        self._idle_handle: asyncio.TimerHandle | None = None
        self._reconnect_handle: asyncio.TimerHandle | None = None
        self._reconnect_at: float | None = None
        self._connect_task: asyncio.Task[None] | None = None
        self._cancel_advert: CALLBACK_TYPE | None = None

    # -- protocol & state --------------------------------------------------

    @property
    def protocol(self) -> Protocol | None:
        return self._proto.protocol

    @property
    def status(self) -> DeskStatus | None:
        return self._proto.status

    @property
    def min_height_cm(self) -> float:
        return self._proto.min_height_cm

    @property
    def max_height_cm(self) -> float:
        return self._proto.max_height_cm

    @property
    def active_min_height_cm(self) -> float | None:
        return self._proto.active_min_height_cm

    @property
    def active_max_height_cm(self) -> float | None:
        return self._proto.active_max_height_cm

    @property
    def desk_memories_cm(self) -> tuple[float | None, float | None, float | None, float | None]:
        return self._proto.memories_cm

    @property
    def collision_sensitivity(self) -> int | None:
        return self._proto.collision_sensitivity

    @property
    def error_state(self) -> str | None:
        return self._proto.error_state

    @property
    def handset_pressing(self) -> bool | None:
        return self._proto.handset_pressing

    @property
    def at_upper_limit(self) -> bool | None:
        return self._proto.at_upper_limit

    @property
    def at_lower_limit(self) -> bool | None:
        return self._proto.at_lower_limit

    @property
    def travel_bounds_cm(self) -> tuple[float, float]:
        """Effective (min, max) travel bounds used to map cover position 0..100%."""
        lo = (
            self.active_min_height_cm
            if self.active_min_height_cm is not None
            else self.min_height_cm
        )
        hi = (
            self.active_max_height_cm
            if self.active_max_height_cm is not None
            else self.max_height_cm
        )
        if hi <= lo:
            return self.min_height_cm, self.max_height_cm
        return lo, hi

    def height_to_position(self, height_cm: float) -> int:
        """Map desk height (cm) to a 0..100 cover position."""
        lo, hi = self.travel_bounds_cm
        if hi <= lo:
            return 0
        pct = round((height_cm - lo) / (hi - lo) * 100)
        return max(0, min(100, pct))

    def position_to_height_cm(self, position: int) -> float:
        """Map a 0..100 cover position to a valid target height (cm)."""
        lo, hi = self.travel_bounds_cm
        raw = lo + (position / 100) * (hi - lo)
        target = round(raw, 1) if self.protocol is Protocol.V2 else round(raw)
        return min(max(target, self.min_height_cm), self.max_height_cm)

    # -- configuration -----------------------------------------------------

    @property
    def keep_connected(self) -> bool:
        return self.entry.options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED)

    @property
    def presets(self) -> list[Preset]:
        items = [
            Preset(item[CONF_PRESET_NAME], float(item[CONF_PRESET_HEIGHT]))
            for item in self.entry.options.get(CONF_PRESETS, [])
        ]
        seen = {item.name for item in items}
        for idx, mem_cm in enumerate(self._proto.memories_cm, start=1):
            if mem_cm is not None:
                name = f"Memory {idx}"
                if name not in seen:
                    items.append(Preset(name, mem_cm))
                    seen.add(name)
        return items

    # -- listeners ---------------------------------------------------------

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Register for status/connection changes; returns the remover."""
        self._listeners.add(update)
        return lambda: self._listeners.discard(update)

    @callback
    def async_add_protocol_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Register for protocol detection changes; returns the remover."""
        self._protocol_listeners.add(update)
        return lambda: self._protocol_listeners.discard(update)

    @callback
    def _dispatch(self) -> None:
        for update in list(self._listeners):
            update()

    # -- lifecycle ---------------------------------------------------------

    async def async_start(self) -> None:
        """Start watching for the desk and connect if configured to."""
        self._cancel_advert = bluetooth.async_register_callback(
            self.hass,
            self._async_on_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
        if self.keep_connected:
            self._schedule_connect()

    async def async_shutdown(self) -> None:
        """Stop everything: advertisement watch, running move, connection."""
        self._closed = True
        if self._cancel_advert:
            self._cancel_advert()
            self._cancel_advert = None
        self._stop_requested.set()
        self._cancel_idle()
        self._cancel_reconnect()
        if self._connect_task is not None and not self._connect_task.done():
            self._connect_task.cancel()
            try:
                await self._connect_task
            except asyncio.CancelledError:
                pass
            self._connect_task = None
        await self._async_disconnect()

    # -- connection --------------------------------------------------------

    def _cancel_reconnect(self) -> None:
        if self._reconnect_handle is not None:
            self._reconnect_handle.cancel()
            self._reconnect_handle = None
        self._reconnect_at = None

    @callback
    def _on_reconnect_timer(self) -> None:
        self._reconnect_handle = None
        self._reconnect_at = None
        if self.keep_connected and not self.connected and not self._closed:
            self._schedule_connect()

    @callback
    def _async_on_advertisement(
        self, service_info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        if self.keep_connected and not self.connected and not self._closed:
            if self._ble_missing:
                self._ble_missing = False
                self._schedule_connect(delay=0.0)
            else:
                self._schedule_connect()

    @callback
    def _schedule_connect(self, *, delay: float | None = None) -> None:
        if (
            self._closed
            or self.connected
            or not self.keep_connected
            or self._connect_lock.locked()
            or (self._connect_task is not None and not self._connect_task.done())
        ):
            return
        now = monotonic()
        if delay is not None:
            wait = max(0.0, delay)
        elif self._last_attempt is None:
            wait = 0.0
        else:
            min_gap = RECONNECT_INITIAL_SECONDS if not self._has_connected else RECONNECT_MIN_SECONDS
            wait = max(0.0, min_gap - (now - self._last_attempt))

        if wait == 0.0:
            self._cancel_reconnect()
            self._last_attempt = now
            self._connect_task = self.entry.async_create_background_task(
                self.hass, self._async_try_connect(), f"{self.address} connect"
            )
            return

        target_at = now + wait
        if self._reconnect_handle is not None and (
            self._reconnect_at is None or target_at >= self._reconnect_at
        ):
            return
        self._cancel_reconnect()
        self._reconnect_at = target_at
        self._reconnect_handle = self.hass.loop.call_later(wait, self._on_reconnect_timer)

    async def _async_try_connect(self) -> None:
        current = asyncio.current_task()
        try:
            await self._async_connect()
        except HomeAssistantError as err:
            _LOGGER.debug("Could not connect to %s: %s", self.address, err)
        finally:
            if self._connect_task is current:
                self._connect_task = None
            if self.keep_connected and not self.connected and not self._closed:
                self._schedule_connect()

    async def _async_connect(self) -> None:
        async with self._connect_lock:
            if self._closed:
                raise HomeAssistantError(f"{self.name} is being unloaded")
            if self._client is not None and self._client.is_connected:
                return
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                self._ble_missing = True
                raise HomeAssistantError(
                    f"{self.name} is not in range of a Bluetooth adapter or proxy "
                    "(close the Stand Up Pls phone app, it can hold the only connection)"
                )
            self._ble_missing = False
            connect_started = monotonic()
            client: BleakClient | None = None
            try:
                client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self.name,
                    self._on_disconnected,
                    max_attempts=3,
                    ble_device_callback=lambda: bluetooth.async_ble_device_from_address(
                        self.hass, self.address, connectable=True
                    ),
                )
                if self._closed:
                    raise HomeAssistantError(f"{self.name} is being unloaded")
                await client.start_notify(NOTIFY_CHAR_UUID, self._on_notify)
                # The module only starts streaming status after its first write.
                await client.write_gatt_char(
                    WRITE_CHAR_UUID, self._proto.wake_frame(), response=False
                )
            except BaseException as err:
                if client is not None:
                    try:
                        await client.disconnect()
                    except BLE_ERRORS:
                        pass
                if isinstance(err, BLE_ERRORS):
                    raise HomeAssistantError(f"Could not connect to {self.name}: {err}") from err
                raise
            self._client = client
            self.connected = True
            self._has_connected = True
            self._cancel_reconnect()
            self._dispatch()

            for attempt in range(2):
                await asyncio.sleep(0.2)
                if (
                    self._closed
                    or self._client is None
                    or self._proto.height_time > connect_started
                ):
                    break
                try:
                    await self._async_write(self._proto.wake_frame())
                    if attempt == 1 and self._proto.protocol is None:
                        await self._async_write(STOP_FRAME)
                except HomeAssistantError:
                    break

    @callback
    def _on_disconnected(self, client: BleakClient) -> None:
        if self._client is not client:
            return
        self._client = None
        self.connected = False
        if self._closed:
            return
        self._dispatch()
        if self.keep_connected:
            self._schedule_connect()

    async def _async_disconnect(self) -> None:
        was_connected = self.connected
        client, self._client = self._client, None
        self.connected = False
        if client is not None:
            try:
                await client.disconnect()
            except BLE_ERRORS:
                pass
        if was_connected and not self._closed:
            self._dispatch()

    @callback
    def _on_notify(self, _char: object, data: bytearray) -> None:
        prev_protocol = self._proto.protocol
        changed = self._proto.feed(bytes(data), monotonic())
        if self._ha_driving and self._proto.handset_pressing:
            self._handset_interrupted = True
            self._stop_requested.set()
        new_protocol = self._proto.protocol
        if new_protocol is not None and new_protocol != prev_protocol:
            _LOGGER.info("%s detected TWD1 protocol %d", self.name, int(new_protocol))
            if self.entry.data.get(CONF_PROTOCOL) != int(new_protocol):
                self.hass.config_entries.async_update_entry(
                    self.entry,
                    data={**self.entry.data, CONF_PROTOCOL: int(new_protocol)},
                )
            for update in list(self._protocol_listeners):
                update()
        if changed:
            self._dispatch()

    def _cancel_idle(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None

    def _touch(self) -> None:
        """Without keep-connected, close the link again after a quiet spell."""
        self._cancel_idle()
        if not self.keep_connected:
            self._idle_handle = self.hass.loop.call_later(
                IDLE_DISCONNECT_SECONDS,
                lambda: self.entry.async_create_background_task(
                    self.hass, self._async_disconnect(), f"{self.address} idle disconnect"
                ),
            )

    async def _async_write(self, frame: bytes) -> None:
        if self._client is None:
            raise HomeAssistantError("not connected")
        try:
            await self._client.write_gatt_char(WRITE_CHAR_UUID, frame, response=False)
        except BLE_ERRORS as err:
            raise HomeAssistantError(f"Bluetooth write failed: {err}") from err

    # -- commands ----------------------------------------------------------

    async def async_move_to(self, height_cm: float) -> None:
        """Drive to a height with the control box's own move-to-height command."""
        if self.protocol is not None:
            min_cm, max_cm = self.min_height_cm, self.max_height_cm
        else:
            min_cm = min(HEIGHT_MIN_CM, P2_HEIGHT_MIN_CM)
            max_cm = max(HEIGHT_MAX_CM, P2_HEIGHT_MAX_CM)
        if not valid_height(height_cm, min_cm, max_cm):
            raise ServiceValidationError(
                f"Height must be between {min_cm:g} and {max_cm:g} cm"
            )
        await self._async_run(MoveKind.TARGET, height_cm)

    async def async_move_up(self) -> None:
        """Drive upward until stopped or the upper limit is reached."""
        if (
            self._move_lock.locked()
            and self._active_move_kind is MoveKind.UP
            and not self._stop_requested.is_set()
        ):
            return
        await self._async_run(MoveKind.UP, None)

    async def async_move_down(self) -> None:
        """Drive downward until stopped or the lower limit is reached."""
        if (
            self._move_lock.locked()
            and self._active_move_kind is MoveKind.DOWN
            and not self._stop_requested.is_set()
        ):
            return
        await self._async_run(MoveKind.DOWN, None)

    async def async_move_to_position(self, position: int) -> None:
        """Drive to a 0..100% cover position."""
        if not 0 <= position <= 100:
            raise ServiceValidationError("Position must be between 0 and 100")
        await self._async_run(MoveKind.TARGET, None, position=position)

    async def async_reset(self) -> None:
        """Run the control box's height reset (re-measures the lowest height)."""
        if (
            self._move_lock.locked()
            and self._active_move_kind is MoveKind.RESET
            and not self._stop_requested.is_set()
        ):
            return
        await self._async_run(MoveKind.RESET, None)

    async def async_set_collision_sensitivity(self, sensitivity: int) -> None:
        """Set protocol 2 collision sensitivity (0 = off, 1–9)."""
        if not valid_p2_sensitivity(sensitivity):
            raise ServiceValidationError(
                f"Collision sensitivity must be between {P2_SENSITIVITY_MIN} and {P2_SENSITIVITY_MAX}"
            )
        if self.protocol is Protocol.V1:
            raise HomeAssistantError(
                "Collision sensitivity is only supported on protocol 2 desks"
            )
        async with self._move_lock:
            try:
                await self._async_connect()
                start = await self._async_first_status(
                    require_height=False, abort_on_stop=False
                )
                if start is None:
                    return
                if self._proto.protocol is not Protocol.V2:
                    raise HomeAssistantError(
                        "Collision sensitivity is only supported on protocol 2 desks"
                    )
                frame = self._proto.sensitivity_frame(sensitivity)
                for _ in range(P2_SETTING_WRITE_COUNT):
                    await self._async_write(frame)
                    await asyncio.sleep(SEND_INTERVAL)
                if self._proto.collision_sensitivity != sensitivity:
                    for step in range(P2_SETTING_CONFIRM_STEPS):
                        if (
                            self._proto.collision_sensitivity == sensitivity
                            or self._closed
                        ):
                            break
                        if step == 2:
                            try:
                                await self._async_write(self._proto.wake_frame())
                            except HomeAssistantError:
                                break
                        await asyncio.sleep(SEND_INTERVAL)
            finally:
                self._touch()

    async def async_stop(self) -> None:
        """Stop a running move; also sends a stop frame when idle."""
        self._stop_requested.set()
        if self._move_lock.locked():
            return  # the running move sends the stop frames itself
        await self._async_connect()
        await self._async_send_stop()
        self._touch()

    async def _async_run(
        self, kind: MoveKind, target: float | None, *, position: int | None = None
    ) -> None:
        self._stop_requested.set()  # ask a previous move to wind down
        async with self._move_lock:
            self._active_move_kind = kind
            self._stop_requested.clear()
            try:
                await self._async_connect()
                if self._stop_requested.is_set():
                    self._touch()
                    return
                start = await self._async_first_status(
                    require_height=(kind is MoveKind.TARGET)
                )
                if start is None:
                    self._touch()
                    return
                if self._proto.handset_pressing:
                    self._touch()
                    raise HomeAssistantError("Move stopped: handset button pressed")
                limit_cm: float | None = None
                if kind is MoveKind.TARGET:
                    if position is not None:
                        target = self.position_to_height_cm(position)
                    assert target is not None
                    if not valid_height(target, self.min_height_cm, self.max_height_cm):
                        raise ServiceValidationError(
                            f"Height must be between {self.min_height_cm:g} and {self.max_height_cm:g} cm"
                        )
                    frame = self._proto.move_to_frame(target)
                elif kind is MoveKind.UP:
                    frame = self._proto.up_frame()
                    limit_cm = self.travel_bounds_cm[1]
                elif kind is MoveKind.DOWN:
                    frame = self._proto.down_frame()
                    limit_cm = self.travel_bounds_cm[0]
                else:
                    frame = self._proto.reset_frame()
                supervisor = MoveSupervisor(
                    kind, target_cm=target, start=start, now=monotonic(), limit_cm=limit_cm
                )
                self.target_cm = target
                self._dispatch()
                abort: str | None = None
                self._handset_interrupted = False
                self._ha_driving = True
                try:
                    while not self._stop_requested.is_set():
                        await self._async_write(frame)
                        try:
                            await asyncio.wait_for(
                                self._stop_requested.wait(), timeout=SEND_INTERVAL
                            )
                        except TimeoutError:
                            pass
                        handset_pressed = bool(
                            self._proto.handset_pressing or self._handset_interrupted
                        )
                        if self._stop_requested.is_set() and not handset_pressed:
                            break
                        now = monotonic()
                        decision = supervisor.update(
                            self._proto.status,
                            now - self._proto.status_time,
                            now,
                            handset_pressing=handset_pressed,
                        )
                        if decision.outcome is Outcome.DONE:
                            break
                        if decision.outcome is Outcome.ABORT:
                            abort = decision.reason
                            break
                finally:
                    self._ha_driving = False
                    handset_interrupted = self._handset_interrupted
                    self._handset_interrupted = False
                    await self._async_send_stop()
                    if (
                        kind is MoveKind.RESET
                        and self._proto.protocol is Protocol.V2
                        and not handset_interrupted
                        and not self._closed
                        and self._client is not None
                    ):
                        try:
                            await self._async_write(self._proto.wake_frame())
                        except HomeAssistantError:
                            pass
                    self.target_cm = None
                    self._dispatch()
                    self._touch()
                if abort:
                    raise HomeAssistantError(f"Move stopped: {abort}")
            finally:
                self._active_move_kind = None

    async def _async_first_status(
        self, *, require_height: bool = True, abort_on_stop: bool = True
    ) -> DeskStatus | None:
        """A fresh status to start a move from.

        An idle desk goes quiet (protocol 1) or only streams limits/memories
        without current height (protocol 2). So if the last height/status is
        stale, send the wake/query frame and wait for a fresh reply.
        """
        deadline = monotonic() + FIRST_STATUS_TIMEOUT
        last_request = 0.0
        attempts = 0
        while monotonic() < deadline:
            if self._closed or (abort_on_stop and self._stop_requested.is_set()):
                return None
            now = monotonic()
            status = self._proto.status
            fresh_status = status is not None and now - self._proto.status_time < 1.0
            fresh_height = not require_height or (
                status is not None
                and status.height_cm is not None
                and now - self._proto.height_time < 1.0
            )
            if fresh_status and fresh_height:
                assert status is not None
                return status
            if now - last_request >= 0.5:
                last_request = now
                await self._async_write(self._proto.wake_frame())
                if attempts > 0 and self._proto.protocol is None:
                    await self._async_write(STOP_FRAME)
                attempts += 1
            await asyncio.sleep(0.1)
        raise HomeAssistantError("The desk is connected but not reporting its height")

    async def _async_send_stop(self) -> None:
        """Best effort: a failed stop must not hide the real error."""
        if self._proto.protocol is Protocol.V2:
            if self._proto.p2_version == P2_VERSION_21 and (
                self._proto.status is None or self._proto.status.moving
            ):
                cancel_frame = self._proto.stop_frame(cancel_auto=True)
                for step in range(15):
                    try:
                        await self._async_write(cancel_frame)
                    except HomeAssistantError:
                        return
                    await asyncio.sleep(SEND_INTERVAL)
                    if (
                        step >= 2
                        and self._proto.status is not None
                        and not self._proto.status.moving
                    ):
                        break

            stop_frame = self._proto.stop_frame(cancel_auto=False)
            for _ in range(3):
                try:
                    await self._async_write(stop_frame)
                except HomeAssistantError:
                    return
                await asyncio.sleep(SEND_INTERVAL)
            return

        for _ in range(3):
            try:
                await self._async_write(STOP_FRAME)
            except HomeAssistantError:
                return
            await asyncio.sleep(SEND_INTERVAL)
