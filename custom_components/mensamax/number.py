"""Week picker for the week plan switches."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import VIEW_WEEKS_AHEAD, VIEW_WEEKS_BACK
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 0

SCHOOL_DAYS = 5


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the week picker."""
    async_add_entities([MensaMaxWeekNumber(entry.runtime_data)])


class MensaMaxWeekNumber(MensaMaxEntity, NumberEntity):
    """Weeks from the current one that the meal switches show (0 = this week)."""

    def __init__(self, coordinator: MensaMaxCoordinator) -> None:
        """Initialise the week picker."""
        super().__init__(
            coordinator,
            NumberEntityDescription(
                key="week",
                translation_key="week",
                native_min_value=-VIEW_WEEKS_BACK,
                native_max_value=VIEW_WEEKS_AHEAD,
                native_step=1,
                mode=NumberMode.BOX,
                entity_category=EntityCategory.CONFIG,
            ),
        )

    @property
    def native_max_value(self) -> float:
        """Return the last week the portal already offers meals for."""
        return max(self.coordinator.weeks_planned(), self.coordinator.view_offset)

    @property
    def native_value(self) -> int:
        """Return the shown week relative to the current one."""
        return self.coordinator.view_offset

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the dates of the shown week."""
        monday = self.coordinator.view_monday()
        days = [monday + timedelta(days=offset) for offset in range(SCHOOL_DAYS)]
        return {
            "week_number": monday.isocalendar().week,
            "year": monday.isocalendar().year,
            "monday": monday.isoformat(),
            "days": [day.isoformat() for day in days],
            "service_days": [
                day.isoformat()
                for day in days
                if (meal_day := self.coordinator.meal_day(day)) and meal_day.meals
            ],
            "today": dt_util.now().date().isoformat(),
        }

    async def async_set_native_value(self, value: float) -> None:
        """Show another week."""
        self.coordinator.set_view_offset(int(value))
