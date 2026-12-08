"""Cover: raise, lower, stop, and position the desk."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import ATTR_POSITION, CoverEntity, CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TimotionDeskConfigEntry
from .coordinator import TimotionDesk
from .entity import TimotionDeskEntity
from .protocol import Direction


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TimotionDeskConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([DeskCover(entry.runtime_data)])


class DeskCover(TimotionDeskEntity, CoverEntity):
    """Desk represented as a cover (0% = lowest, 100% = highest)."""

    _attr_name = None
    _attr_icon = "mdi:desk"
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )

    def __init__(self, desk: TimotionDesk) -> None:
        super().__init__(desk, "desk")
        self._attr_translation_key = None

    @property
    def current_cover_position(self) -> int | None:
        status = self.desk.status
        if status is None or status.height_cm is None:
            return None
        return self.desk.height_to_position(status.height_cm)

    @property
    def is_closed(self) -> bool | None:
        position = self.current_cover_position
        return None if position is None else position == 0

    @property
    def is_opening(self) -> bool | None:
        status = self.desk.status
        return status.direction is Direction.UP if status is not None else None

    @property
    def is_closing(self) -> bool | None:
        status = self.desk.status
        return status.direction is Direction.DOWN if status is not None else None

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self.desk.async_move_up()

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self.desk.async_move_down()

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self.desk.async_stop()

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self.desk.async_move_to_position(int(kwargs[ATTR_POSITION]))
