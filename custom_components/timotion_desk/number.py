"""Number: drive the desk to any height."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TimotionDeskConfigEntry
from .coordinator import TimotionDesk
from .entity import TimotionDeskEntity
from .protocol import Protocol


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TimotionDeskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([TargetHeight(entry.runtime_data)])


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
