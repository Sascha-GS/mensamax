"""Button to cancel today's meal, e.g. when the child is ill."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import MensaMaxConfigEntry
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 1

CANCEL_TODAY = EntityDescription(key="cancel_today", translation_key="cancel_today")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([MensaMaxCancelTodayButton(entry.runtime_data, CANCEL_TODAY)])


class MensaMaxCancelTodayButton(MensaMaxEntity, ButtonEntity):
    """Cancel today's meal; available until the cancel deadline."""

    @property
    def available(self) -> bool:
        """Return True if today's meal can still be cancelled."""
        if not super().available:
            return False
        meal = self.coordinator.ordered_meal(dt_util.now().date())
        if meal is None:
            return False
        return meal.cancel_deadline is None or dt_util.now() < meal.cancel_deadline

    async def async_press(self) -> None:
        """Cancel today's meal."""
        await self.coordinator.async_cancel(dt_util.now().date())
