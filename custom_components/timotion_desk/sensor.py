"""Sensors: height, state, and protocol 2 diagnostic sensors."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TimotionDeskConfigEntry
from .coordinator import TimotionDesk
from .entity import TimotionDeskEntity
from .protocol import P2_ERROR_STATES, Protocol

STATES = ["idle", "moving_up", "moving_down", "reset_mode"]


def _protocol2_sensors(desk: TimotionDesk) -> list[SensorEntity]:
    return [
        MinHeightSensor(desk),
        MaxHeightSensor(desk),
        CollisionSensitivitySensor(desk),
        ErrorSensor(desk),
        *(MemoryHeightSensor(desk, slot) for slot in range(1, 5)),
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TimotionDeskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    desk = entry.runtime_data
    async_add_entities([HeightSensor(desk), StateSensor(desk)])
    if desk.protocol is Protocol.V2:
        async_add_entities(_protocol2_sensors(desk))
    elif desk.protocol is None:
        added = False

        @callback
        def _on_protocol_detected() -> None:
            nonlocal added
            if desk.protocol is None:
                return
            if not added and desk.protocol is Protocol.V2:
                added = True
                async_add_entities(_protocol2_sensors(desk))
            remove_listener()

        remove_listener = desk.async_add_protocol_listener(_on_protocol_detected)
        entry.async_on_unload(remove_listener)


class HeightSensor(TimotionDeskEntity, SensorEntity):
    """Current desk height."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfLength.CENTIMETERS

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "height")

    @property
    def suggested_display_precision(self) -> int:
        return 1 if self.desk.protocol is Protocol.V2 else 0

    @property
    def native_value(self) -> float | None:
        # None while the control box is in reset mode (it reports a sentinel).
        return self.desk.status.height_cm if self.desk.status else None


class MinHeightSensor(TimotionDeskEntity, SensorEntity):
    """Lower height limit reported by a protocol 2 desk."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfLength.CENTIMETERS
    _attr_suggested_display_precision = 1

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "min_height")

    @property
    def native_value(self) -> float | None:
        return self.desk.active_min_height_cm


class MaxHeightSensor(TimotionDeskEntity, SensorEntity):
    """Upper height limit reported by a protocol 2 desk."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfLength.CENTIMETERS
    _attr_suggested_display_precision = 1

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "max_height")

    @property
    def native_value(self) -> float | None:
        return self.desk.active_max_height_cm


class CollisionSensitivitySensor(TimotionDeskEntity, SensorEntity):
    """Anti-collision sensitivity reported by a protocol 2 desk."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:vibrate"

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "collision_sensitivity")

    @property
    def native_value(self) -> int | None:
        return self.desk.collision_sensitivity


class ErrorSensor(TimotionDeskEntity, SensorEntity):
    """Error status reported by a protocol 2 desk."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = list(P2_ERROR_STATES)

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "error")

    @property
    def icon(self) -> str:
        return "mdi:check-circle" if self.native_value in (None, "ok") else "mdi:alert-circle"

    @property
    def native_value(self) -> str | None:
        return self.desk.error_state


class MemoryHeightSensor(TimotionDeskEntity, SensorEntity):
    """Saved handset memory slot height reported by a protocol 2 desk."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfLength.CENTIMETERS
    _attr_suggested_display_precision = 1

    def __init__(self, desk: TimotionDesk, slot: int) -> None:
        super().__init__(desk, f"memory_{slot}")
        self._slot = slot
        self._attr_icon = f"mdi:numeric-{slot}-box-outline"

    @property
    def native_value(self) -> float | None:
        return self.desk.desk_memories_cm[self._slot - 1]


class StateSensor(TimotionDeskEntity, SensorEntity):
    """What the desk is doing right now."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "state")

    @property
    def native_value(self) -> str | None:
        status = self.desk.status
        if status is None:
            return None
        if status.reset_mode:
            return "reset_mode"
        return f"moving_{status.direction}" if status.moving else "idle"
