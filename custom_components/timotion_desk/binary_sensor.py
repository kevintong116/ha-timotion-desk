"""Binary sensors: moving, collision, connected, and protocol 2 diagnostics."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TimotionDeskConfigEntry
from .coordinator import TimotionDesk
from .entity import TimotionDeskEntity
from .protocol import Protocol


def _protocol2_binary_sensors(desk: TimotionDesk) -> list[BinarySensorEntity]:
    return [
        HandsetPressingSensor(desk),
        LowerLimitReachedSensor(desk),
        UpperLimitReachedSensor(desk),
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TimotionDeskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    desk = entry.runtime_data
    async_add_entities([MovingSensor(desk), CollisionSensor(desk), ConnectedSensor(desk)])
    if desk.protocol is Protocol.V2:
        async_add_entities(_protocol2_binary_sensors(desk))
    elif desk.protocol is None:
        added = False

        @callback
        def _on_protocol_detected() -> None:
            nonlocal added
            if desk.protocol is None:
                return
            if not added and desk.protocol is Protocol.V2:
                added = True
                async_add_entities(_protocol2_binary_sensors(desk))
            remove_listener()

        remove_listener = desk.async_add_protocol_listener(_on_protocol_detected)
        entry.async_on_unload(remove_listener)


class MovingSensor(TimotionDeskEntity, BinarySensorEntity):
    """On while the motors run, whoever started the move (handset, app or HA)."""

    _attr_device_class = BinarySensorDeviceClass.MOVING

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "moving")

    @property
    def is_on(self) -> bool | None:
        return self.desk.status.moving if self.desk.status else None


class CollisionSensor(TimotionDeskEntity, BinarySensorEntity):
    """On while the anti-collision sensor has tripped and the desk is reversing."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "collision")

    @property
    def is_on(self) -> bool | None:
        return self.desk.status.collision if self.desk.status else None


class ConnectedSensor(TimotionDeskEntity, BinarySensorEntity):
    """Whether we currently hold the desk's single Bluetooth connection."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "connected")

    @property
    def is_on(self) -> bool:
        return self.desk.connected


class HandsetPressingSensor(TimotionDeskEntity, BinarySensorEntity):
    """Whether a handset button is being pressed on a protocol 2 desk."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:gesture-tap-button"

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "handset_pressing")

    @property
    def is_on(self) -> bool | None:
        return self.desk.handset_pressing


class LowerLimitReachedSensor(TimotionDeskEntity, BinarySensorEntity):
    """Whether the lower travel limit has been reached on a protocol 2 desk."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:arrow-collapse-down"

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "lower_limit_reached")

    @property
    def is_on(self) -> bool | None:
        return self.desk.at_lower_limit


class UpperLimitReachedSensor(TimotionDeskEntity, BinarySensorEntity):
    """Whether the upper travel limit has been reached on a protocol 2 desk."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:arrow-collapse-up"

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "upper_limit_reached")

    @property
    def is_on(self) -> bool | None:
        return self.desk.at_upper_limit
