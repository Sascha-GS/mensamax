"""Buttons to cancel today's or tomorrow's meal, e.g. when the child is ill."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

from .coordinator import MensaMaxConfigEntry
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class MensaMaxCancelDescription(ButtonEntityDescription):
    """Describes a cancel button."""

    days_ahead: int


BUTTONS = (
    MensaMaxCancelDescription(
        key="cancel_today", translation_key="cancel_today", days_ahead=0
    ),
    MensaMaxCancelDescription(
        key="cancel_tomorrow", translation_key="cancel_tomorrow", days_ahead=1
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    async_add_entities(
        MensaMaxCancelButton(entry.runtime_data, description) for description in BUTTONS
    )


class MensaMaxCancelButton(MensaMaxEntity, ButtonEntity):
    """Cancel the meal of a day; available until the cancel deadline."""

    entity_description: MensaMaxCancelDescription
    _unsub_deadline: CALLBACK_TYPE | None = None

    @property
    def _day(self) -> date:
        return dt_util.now().date() + timedelta(days=self.entity_description.days_ahead)

    @property
    def available(self) -> bool:
        """Return True if the meal can still be cancelled."""
        if not super().available:
            return False
        meal = self.coordinator.ordered_meal(self._day)
        if meal is None:
            return False
        return meal.cancel_deadline is None or dt_util.now() < meal.cancel_deadline

    async def async_added_to_hass(self) -> None:
        """Schedule the button to become unavailable at the cancel deadline."""
        await super().async_added_to_hass()
        self._schedule_deadline()

    async def async_will_remove_from_hass(self) -> None:
        """Stop the deadline timer."""
        if self._unsub_deadline:
            self._unsub_deadline()
            self._unsub_deadline = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._schedule_deadline()
        super()._handle_coordinator_update()

    @callback
    def _schedule_deadline(self) -> None:
        if self._unsub_deadline:
            self._unsub_deadline()
            self._unsub_deadline = None
        meal = (
            self.coordinator.ordered_meal(self._day) if self.coordinator.data else None
        )
        if meal and meal.cancel_deadline and meal.cancel_deadline > dt_util.now():
            self._unsub_deadline = async_track_point_in_time(
                self.hass, self._deadline_reached, meal.cancel_deadline
            )

    @callback
    def _deadline_reached(self, _now) -> None:
        self._unsub_deadline = None
        self.async_write_ha_state()

    async def async_press(self) -> None:
        """Cancel the meal."""
        await self.coordinator.async_cancel(self._day)
