"""Calendars of the MensaMax integration."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.helpers.entity import EntityDescription

try:  # Home Assistant 2026.12+
    from homeassistant.components.calendar import (
        CalendarEntityDescription as _Description,
    )
except ImportError:  # pragma: no cover - older Home Assistant
    _Description = EntityDescription  # type: ignore[assignment,misc]
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import Meal, MealDay
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 0
MAX_RANGE = timedelta(days=120)

ORDERS = _Description(key="orders", translation_key="orders")
MENU_PLAN = _Description(key="menu_plan", translation_key="menu_plan")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the calendars."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            MensaMaxCalendar(coordinator, ORDERS, only_ordered=True),
            MensaMaxCalendar(coordinator, MENU_PLAN, only_ordered=False),
        ]
    )


def _event(meal: Meal, with_menu: bool) -> CalendarEvent:
    summary = f"{meal.menu_name}: {meal.title}" if with_menu else meal.title
    details = [meal.description]
    if meal.price is not None:
        details.append(f"{meal.price:.2f} €".replace(".", ","))
    if meal.ordered:
        details.append("✔ bestellt" + (" · abgeholt" if meal.picked_up else ""))
    return CalendarEvent(
        start=meal.day,
        end=meal.day + timedelta(days=1),
        summary=summary,
        description="\n".join(details),
        uid=f"mensamax-{meal.id}",
    )


class MensaMaxCalendar(MensaMaxEntity, CalendarEntity):
    """Calendar with the ordered meals or the whole menu plan."""

    def __init__(
        self,
        coordinator: MensaMaxCoordinator,
        description: EntityDescription,
        only_ordered: bool,
    ) -> None:
        """Initialise the calendar."""
        super().__init__(coordinator, description)
        self._only_ordered = only_ordered

    def _events(self, days: dict[date, MealDay]) -> list[CalendarEvent]:
        events: list[CalendarEvent] = []
        for day in sorted(days):
            meals = days[day].ordered_meals if self._only_ordered else days[day].meals
            events.extend(_event(meal, not self._only_ordered) for meal in meals)
        return events

    @property
    def event(self) -> CalendarEvent | None:
        """Return the current or next event."""
        today = dt_util.now().date()
        upcoming = {d: v for d, v in self.coordinator.data.days.items() if d >= today}
        events = self._events(upcoming)
        return events[0] if events else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return the events between start_date and end_date."""
        start = dt_util.as_local(start_date).date()
        end = min(dt_util.as_local(end_date).date(), start + MAX_RANGE)
        days = await self.coordinator.async_get_days(start, end)
        return self._events(days)
