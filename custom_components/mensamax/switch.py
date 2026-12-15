"""Switches to order meals, one per day and menu, like the portal's plan."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import Meal
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 1

WEEKS = ("this_week", "next_week", "week_after_next")
SCHOOL_DAYS = 5
MIN_MENUS = 2
WEEKDAYS = {
    "de": ("Mo", "Di", "Mi", "Do", "Fr"),
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri"),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one switch per school day and menu for three weeks."""
    coordinator = entry.runtime_data
    menus = max(
        [MIN_MENUS]
        + [
            meal.position
            for day in coordinator.data.days.values()
            for meal in day.meals
        ]
    )
    names = WEEKDAYS["de" if hass.config.language.startswith("de") else "en"]
    async_add_entities(
        MensaMaxMealSwitch(coordinator, week, weekday, menu, names[weekday])
        for week in range(len(WEEKS))
        for weekday in range(SCHOOL_DAYS)
        for menu in range(1, menus + 1)
    )


class MensaMaxMealSwitch(MensaMaxEntity, SwitchEntity):
    """On means this menu is ordered for this day."""

    def __init__(
        self,
        coordinator: MensaMaxCoordinator,
        week: int,
        weekday: int,
        menu: int,
        weekday_name: str,
    ) -> None:
        """Initialise the switch."""
        key = f"order_{WEEKS[week]}_{weekday}_{menu}"
        super().__init__(
            coordinator,
            EntityDescription(key=key, translation_key=f"order_{WEEKS[week]}"),
        )
        self._week = week
        self._weekday = weekday
        self._menu = menu
        self._attr_translation_placeholders = {
            "weekday": weekday_name,
            "menu": str(menu),
        }

    @property
    def day(self) -> date:
        """Return the date this switch currently stands for."""
        today = dt_util.now().date()
        monday = today - timedelta(days=today.weekday())
        return monday + timedelta(weeks=self._week, days=self._weekday)

    @property
    def meal(self) -> Meal | None:
        """Return the meal of this slot."""
        meal_day = self.coordinator.data.days.get(self.day)
        if meal_day is None:
            return None
        return next((m for m in meal_day.meals if m.position == self._menu), None)

    @property
    def available(self) -> bool:
        """Return True if a meal is offered in this slot."""
        return super().available and self.meal is not None

    @property
    def is_on(self) -> bool | None:
        """Return True if the meal is ordered."""
        meal = self.meal
        return meal.ordered if meal else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the meal of the slot."""
        meal = self.meal
        attributes: dict[str, Any] = {
            "date": self.day.isoformat(),
            "menu_number": self._menu,
        }
        if meal:
            attributes.update(
                {
                    "meal": meal.title,
                    "description": meal.description,
                    "price": meal.price,
                    "vegetarian": meal.vegetarian,
                    "picked_up": meal.picked_up,
                    "order_deadline": meal.order_deadline.isoformat()
                    if meal.order_deadline
                    else None,
                    "cancel_deadline": meal.cancel_deadline.isoformat()
                    if meal.cancel_deadline
                    else None,
                    "rating": self.coordinator.rating(meal.dish_id),
                }
            )
            if dish := self.coordinator.dishes.get(meal.dish_id or -1):
                attributes["times_offered"] = dish.offered
                attributes["times_ordered"] = dish.ordered
                attributes["last_ordered"] = (
                    dish.last_ordered.isoformat() if dish.last_ordered else None
                )
        return attributes

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Order the meal, replacing another menu of the same day."""
        await self.coordinator.async_order(self.day, self._menu, replace_other=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Cancel the meal."""
        if self.is_on:
            await self.coordinator.async_cancel(self.day)
