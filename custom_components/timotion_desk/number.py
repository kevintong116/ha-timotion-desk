"""Number: drive the desk to any height and configure protocol 2 collision sensitivity."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TimotionDeskConfigEntry
from .coordinator import TimotionDesk
from .entity import TimotionDeskEntity
from .protocol import P2_SENSITIVITY_MAX, P2_SENSITIVITY_MIN, Protocol


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TimotionDeskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    desk = entry.runtime_data
    async_add_entities([TargetHeight(desk)])
    if desk.protocol is Protocol.V2:
        async_add_entities([CollisionSensitivityNumber(desk)])
    elif desk.protocol is None:
        added = False

        @callback
        def _on_protocol_detected() -> None:
            nonlocal added
            if desk.protocol is None:
                return
            if not added and desk.protocol is Protocol.V2:
                added = True
                async_add_entities([CollisionSensitivityNumber(desk)])
            remove_listener()

        remove_listener = desk.async_add_protocol_listener(_on_protocol_detected)
        entry.async_on_unload(remove_listener)


class TargetHeight(TimotionDeskEntity, NumberEntity):
    """Shows the target while moving, otherwise the current height."""

    _attr_device_class = NumberDeviceClass.DISTANCE
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfLength.CENTIMETERS

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "target_height")

    @property
    def native_min_value(self) -> float:
        return self.desk.min_height_cm

    @property
    def native_max_value(self) -> float:
        return self.desk.max_height_cm

    @property
    def native_step(self) -> float:
        return 0.1 if self.desk.protocol is Protocol.V2 else 1

    @property
    def native_value(self) -> float | None:
        if self.desk.target_cm is not None:
            return self.desk.target_cm
        return self.desk.status.height_cm if self.desk.status else None

    async def async_set_native_value(self, value: float) -> None:
        target = round(value, 1) if self.desk.protocol is Protocol.V2 else round(value)
        await self.desk.async_move_to(target)


class CollisionSensitivityNumber(TimotionDeskEntity, NumberEntity):
    """Anti-collision sensitivity setting for protocol 2 desks (0 = off, 1–9)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:vibrate"
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = P2_SENSITIVITY_MIN
    _attr_native_max_value = P2_SENSITIVITY_MAX
    _attr_native_step = 1

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "collision_sensitivity")

    @property
    def native_value(self) -> float | None:
        return self.desk.collision_sensitivity

    async def async_set_native_value(self, value: float) -> None:
        await self.desk.async_set_collision_sensitivity(round(value))
