"""Data update coordinator of the MensaMax integration."""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import replace
from datetime import date, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    Booking,
    Meal,
    MealDay,
    MensaMaxAuthError,
    MensaMaxClient,
    MensaMaxData,
    MensaMaxError,
    MensaMaxOrderError,
    Message,
    Pickup,
)
from .const import (
    DOMAIN,
    EVENT_MEAL_PICKED_UP,
    EVENT_NEW_MESSAGE,
    HISTORY_WEEKS,
    MESSAGES_KEPT,
    PLAN_DAYS_AFTER,
    PLAN_DAYS_BEFORE,
    SLOW_UPDATE_EVERY,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

type MensaMaxConfigEntry = ConfigEntry[MensaMaxCoordinator]


class MensaMaxCoordinator(DataUpdateCoordinator[MensaMaxData]):
    """Poll MensaMax and run orders."""

    config_entry: MensaMaxConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: MensaMaxConfigEntry, client: MensaMaxClient
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self._update_count = 0
        self._force_slow = True
        self._seen_message_ids: set[int] | None = None
        self._history: dict[date, Pickup] = {}
        self._history_day: date | None = None

    # -- polling -----------------------------------------------------------

    def plan_range(self) -> tuple[date, date]:
        """Return the date range of the menu plan kept in memory."""
        today = dt_util.now().date()
        monday = today - timedelta(days=today.weekday())
        return (
            monday - timedelta(days=PLAN_DAYS_BEFORE),
            monday + timedelta(days=PLAN_DAYS_AFTER),
        )

    async def _async_update_data(self) -> MensaMaxData:
        today = dt_util.now().date()
        start, end = self.plan_range()
        slow = self._force_slow or self._update_count % SLOW_UPDATE_EVERY == 0
        previous = self.data
        try:
            account, balance = await self.client.get_account()
            days = await self.client.get_meal_plan(start, end)
            if self._history_day != today:
                # Past weeks do not change: read them once a day.
                history: dict[date, Pickup] = {}
                for weeks_back in range(1, HISTORY_WEEKS + 1):
                    history.update(
                        await self.client.get_pickups(
                            today - timedelta(weeks=weeks_back)
                        )
                    )
                self._history, self._history_day = history, today
            pickups = {**self._history, **await self.client.get_pickups(today)}
            if slow or previous is None:
                messages = (await self.client.get_messages())[:MESSAGES_KEPT]
                bookings = await self.client.get_bookings(
                    today.replace(day=1) - timedelta(days=62), today
                )
            else:
                messages, bookings = previous.messages, previous.bookings
        except MensaMaxAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except MensaMaxError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self._update_count += 1
        self._force_slow = False
        data = MensaMaxData(
            account=account,
            balance=balance,
            days=days,
            pickups=pickups,
            messages=messages,
            bookings=bookings,
        )
        self._fire_events(previous, data)
        return data

    def _fire_events(self, previous: MensaMaxData | None, data: MensaMaxData) -> None:
        ids = {message.id for message in data.messages}
        if self._seen_message_ids is None:
            self._seen_message_ids = ids
        else:
            for message in reversed(data.messages):
                if message.id in self._seen_message_ids:
                    continue
                self.hass.bus.async_fire(
                    EVENT_NEW_MESSAGE,
                    {
                        "config_entry_id": self.config_entry.entry_id,
                        "message_id": message.id,
                        "title": message.title,
                        "text": message.text,
                    },
                )
            self._seen_message_ids |= ids

        if previous is None:
            return
        today = dt_util.now().date()
        before, now = self._meal_of(previous, today), self._meal_of(data, today)
        if now and now.picked_up and not (before and before.picked_up):
            pickup = data.pickups.get(today)
            self.hass.bus.async_fire(
                EVENT_MEAL_PICKED_UP,
                {
                    "config_entry_id": self.config_entry.entry_id,
                    "date": today.isoformat(),
                    "menu": now.menu_name,
                    "meal": now.title,
                    "issued_at": pickup.issued_at.isoformat()
                    if pickup and pickup.issued_at
                    else None,
                },
            )

    # -- lookups -----------------------------------------------------------

    @staticmethod
    def _meal_of(data: MensaMaxData, day: date) -> Meal | None:
        meal_day = data.days.get(day)
        if meal_day and meal_day.ordered_meals:
            return meal_day.ordered_meals[0]
        return None

    def ordered_meal(self, day: date) -> Meal | None:
        """Return the meal ordered for day."""
        return self._meal_of(self.data, day) if self.data else None

    def next_ordered_meal(self, after: date) -> Meal | None:
        """Return the first ordered meal on or after a day."""
        if not self.data:
            return None
        for day in sorted(self.data.days):
            if day >= after and (meal := self._meal_of(self.data, day)):
                return meal
        return None

    async def async_get_days(self, start: date, end: date) -> dict[date, MealDay]:
        """Return menu plan days, fetching them if not in memory."""
        kept_start, kept_end = self.plan_range()
        if self.data and kept_start <= start and end <= kept_end:
            return {d: v for d, v in self.data.days.items() if start <= d <= end}
        try:
            return await self.client.get_meal_plan(start, end)
        except MensaMaxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    def pickups_since(self, start: date) -> list[Pickup]:
        """Return the orders from start until yesterday, newest first."""
        if not self.data:
            return []
        today = dt_util.now().date()
        return sorted(
            (p for d, p in self.data.pickups.items() if start <= d < today),
            key=lambda p: p.day,
            reverse=True,
        )

    @property
    def latest_message(self) -> Message | None:
        """Return the newest message."""
        return self.data.messages[0] if self.data and self.data.messages else None

    def bookings_in_month(self, day: date) -> list[Booking]:
        """Return the bookings of the month of day."""
        if not self.data:
            return []
        return [
            b
            for b in self.data.bookings
            if b.day.year == day.year and b.day.month == day.month
        ]

    # -- ordering ----------------------------------------------------------

    async def async_find_meal(self, day: date, menu: int) -> Meal:
        """Return menu number `menu` of a day, or raise a validation error."""
        days = await self.async_get_days(day, day)
        meal_day = days.get(day)
        if meal_day is None or not meal_day.meals:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_menu",
                translation_placeholders={"date": day.isoformat()},
            )
        for meal in meal_day.meals:
            if meal.position == menu:
                return meal
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_menu",
            translation_placeholders={
                "date": day.isoformat(),
                "menu": str(menu),
                "available": ", ".join(str(m.position) for m in meal_day.meals),
            },
        )

    async def async_order(
        self, day: date, menu: int, *, replace_other: bool = False
    ) -> Meal:
        """Order menu number `menu` for day after checking the rules.

        With replace_other, a different menu ordered for that day is cancelled
        first, as the portal does when another menu is picked.
        """
        meal = await self.async_find_meal(day, menu)
        meal_day = (await self.async_get_days(day, day))[day]
        if meal.ordered:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="already_ordered",
                translation_placeholders={"date": day.isoformat(), "menu": str(menu)},
            )
        now = dt_util.now()
        if not meal_day.self_order_allowed or meal.max_quantity < 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="order_not_allowed",
                translation_placeholders={"date": day.isoformat()},
            )
        if meal.order_deadline and now > meal.order_deadline:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="order_deadline_passed",
                translation_placeholders={
                    "deadline": dt_util.as_local(meal.order_deadline).strftime(
                        "%d.%m.%Y %H:%M"
                    )
                },
            )
        if other := next((m for m in meal_day.ordered_meals if m.id != meal.id), None):
            if not replace_other:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="other_menu_ordered",
                    translation_placeholders={
                        "date": day.isoformat(),
                        "menu": str(other.position),
                    },
                )
            await self.async_cancel(day)
        await self._async_write(self.client.order_meal(meal.id))
        return replace(meal, ordered_quantity=1)

    async def async_cancel(self, day: date) -> Meal:
        """Cancel the meal ordered for day."""
        days = await self.async_get_days(day, day)
        meal_day = days.get(day)
        meal = (
            meal_day.ordered_meals[0] if meal_day and meal_day.ordered_meals else None
        )
        if meal is None or meal_day is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="nothing_ordered",
                translation_placeholders={"date": day.isoformat()},
            )
        if not meal_day.self_cancel_allowed:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cancel_not_allowed",
                translation_placeholders={"date": day.isoformat()},
            )
        if meal.cancel_deadline and dt_util.now() > meal.cancel_deadline:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cancel_deadline_passed",
                translation_placeholders={
                    "deadline": dt_util.as_local(meal.cancel_deadline).strftime(
                        "%d.%m.%Y %H:%M"
                    )
                },
            )
        await self._async_write(self.client.cancel_meal(meal.id, meal.ordered_quantity))
        return meal

    async def async_mark_message_read(self, message_id: int) -> None:
        """Mark a message as read."""
        await self._async_write(self.client.mark_message_read(message_id))

    async def _async_write(self, call: Coroutine[Any, Any, None]) -> None:
        try:
            await call
        except MensaMaxOrderError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="order_refused",
                translation_placeholders={"error": str(err)},
            ) from err
        except MensaMaxAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except MensaMaxError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self._force_slow = True
        await self.async_request_refresh()
