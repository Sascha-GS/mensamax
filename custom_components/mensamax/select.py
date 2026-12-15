"""Rating of the last meal (own stars, 1 to 5)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MAX_STARS, MensaMaxConfigEntry
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 1

NO_RATING = "none"
OPTIONS = [NO_RATING, *(str(stars) for stars in range(1, MAX_STARS + 1))]
RATING = EntityDescription(key="rating", translation_key="rating")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the rating select."""
    async_add_entities([MensaMaxRatingSelect(entry.runtime_data, RATING)])


class MensaMaxRatingSelect(MensaMaxEntity, SelectEntity):
    """Stars for the dish of the last ordered meal."""

    _attr_options = OPTIONS

    @property
    def available(self) -> bool:
        """Return True if there is a meal to rate."""
        return super().available and self.coordinator.last_eaten_meal() is not None

    @property
    def current_option(self) -> str | None:
        """Return the stored stars of the dish."""
        meal = self.coordinator.last_eaten_meal()
        if meal is None:
            return None
        rating = self.coordinator.rating(meal.dish_id)
        return str(rating) if rating else NO_RATING

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the meal being rated."""
        meal = self.coordinator.last_eaten_meal()
        if meal is None:
            return {}
        dish = self.coordinator.dishes.get(meal.dish_id or -1)
        return {
            "date": meal.day.isoformat(),
            "meal": meal.title,
            "dish_id": meal.dish_id,
            "times_offered": dish.offered if dish else None,
            "times_ordered": dish.ordered if dish else None,
        }

    async def async_select_option(self, option: str) -> None:
        """Store the rating."""
        meal = self.coordinator.last_eaten_meal()
        if meal is not None:
            await self.coordinator.async_rate(
                meal, 0 if option == NO_RATING else int(option)
            )
