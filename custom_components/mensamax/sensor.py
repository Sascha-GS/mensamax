"""Sensors of the MensaMax integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .api import Meal
from .const import HISTORY_WEEKS, STATS_DAYS
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 0
MAX_STATE = 255
MAX_TEXT = 4000
MAX_DISHES = 60


def _tomorrow() -> date:
    return _today() + timedelta(days=1)


def _today() -> date:
    return dt_util.now().date()


def _meal_attributes(meal: Meal | None) -> dict[str, Any]:
    if meal is None:
        return {}
    return {
        "date": meal.day.isoformat(),
        "menu": meal.menu_name,
        "starters": meal.starters,
        "main_courses": meal.main_courses,
        "desserts": meal.desserts,
        "vegetarian": meal.vegetarian,
        "price": meal.price,
        "picked_up": meal.picked_up,
        "cancel_deadline": meal.cancel_deadline.isoformat()
        if meal.cancel_deadline
        else None,
    }


def _next_meal(coordinator: MensaMaxCoordinator) -> Meal | None:
    """Return the next meal still to come; today's counts until picked up."""
    today = _today()
    meal = coordinator.next_ordered_meal(today)
    if meal and meal.day == today and meal.picked_up:
        meal = coordinator.next_ordered_meal(today + timedelta(days=1))
    return meal


STATE_NOTHING_ORDERED = "nothing_ordered"
STATE_NO_SERVICE = "no_service"


def _meal_state(
    coordinator: MensaMaxCoordinator, meal: Meal | None, day: date | None
) -> str:
    """Return the meal title, or why there is none (translated by the frontend)."""
    if meal is not None:
        return _short(meal.title) or STATE_NOTHING_ORDERED
    if day is not None:
        meal_day = coordinator.data.days.get(day)
        if meal_day is None or not meal_day.meals:
            return STATE_NO_SERVICE
    return STATE_NOTHING_ORDERED


def _short(text: str | None) -> str | None:
    if not text:
        return None
    return text if len(text) <= MAX_STATE else text[: MAX_STATE - 1] + "…"


def _month_costs(coordinator: MensaMaxCoordinator) -> float | None:
    if not coordinator.data:
        return None
    return round(
        sum(
            abs(b.amount)
            for b in coordinator.bookings_in_month(_today())
            if b.type == "MENU"
        ),
        2,
    )


def _last_deposit(coordinator: MensaMaxCoordinator):
    if not coordinator.data:
        return None
    return next((b for b in coordinator.data.bookings if b.type == "DEPOSIT"), None)


def _next_order_deadline(
    coordinator: MensaMaxCoordinator,
) -> tuple[datetime, date] | None:
    """Return the next order deadline of a day that has nothing ordered yet."""
    if not coordinator.data:
        return None
    now = dt_util.now()
    for day in sorted(coordinator.data.days):
        meal_day = coordinator.data.days[day]
        if day < now.date() or meal_day.ordered_meals or not meal_day.meals:
            continue
        deadlines = [m.order_deadline for m in meal_day.meals if m.order_deadline]
        if deadlines and (deadline := min(deadlines)) > now:
            return deadline, day
    return None


def _pickup_stats(coordinator: MensaMaxCoordinator) -> dict[str, Any]:
    """Return pick-up statistics of the last STATS_DAYS days."""
    today = _today()
    recent = coordinator.pickups_since(today - timedelta(days=STATS_DAYS))
    times = [dt_util.as_local(p.issued_at) for p in recent if p.issued_at is not None]
    minutes = [t.hour * 60 + t.minute for t in times]
    history = coordinator.pickups_since(today - timedelta(weeks=HISTORY_WEEKS))
    return {
        "average": f"{int(sum(minutes) / len(minutes)) // 60:02d}:"
        f"{int(sum(minutes) / len(minutes)) % 60:02d}"
        if minutes
        else None,
        "attributes": {
            "count": len(minutes),
            "earliest": min(t.strftime("%H:%M") for t in times) if times else None,
            "latest": max(t.strftime("%H:%M") for t in times) if times else None,
            "history": [
                {
                    "date": p.day.isoformat(),
                    "time": dt_util.as_local(p.issued_at).strftime("%H:%M")
                    if p.issued_at
                    else None,
                }
                for p in history
            ],
        },
        "missed": [p.day.isoformat() for p in recent if p.issued_at is None],
    }


def _dish_attributes(coordinator: MensaMaxCoordinator) -> dict[str, Any]:
    """Return the dishes, most often ordered first, and the rated ones."""
    dishes = sorted(
        coordinator.dishes.values(),
        key=lambda d: (-d.ordered, -d.offered, d.name.lower()),
    )
    rated = [d for d in dishes if d.rating]
    return {
        "dishes": [d.as_dict() for d in dishes[:MAX_DISHES]],
        "rated": [
            d.as_dict() for d in sorted(rated, key=lambda d: (-(d.rating or 0), d.name))
        ],
        "repeated": sum(1 for d in dishes if d.offered > 1),
    }


@dataclass(frozen=True, kw_only=True)
class MensaMaxSensorDescription(SensorEntityDescription):
    """Describe a MensaMax sensor."""

    value_fn: Callable[[MensaMaxCoordinator], StateType | datetime]
    attr_fn: Callable[[MensaMaxCoordinator], dict[str, Any]] = lambda _: {}


SENSORS: tuple[MensaMaxSensorDescription, ...] = (
    MensaMaxSensorDescription(
        key="balance",
        translation_key="balance",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement="EUR",
        suggested_display_precision=2,
        value_fn=lambda c: c.data.balance.current,
    ),
    MensaMaxSensorDescription(
        key="balance_including_orders",
        translation_key="balance_including_orders",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement="EUR",
        suggested_display_precision=2,
        value_fn=lambda c: c.data.balance.including_orders,
    ),
    MensaMaxSensorDescription(
        key="meal_today",
        translation_key="meal_today",
        value_fn=lambda c: _meal_state(c, c.ordered_meal(_today()), _today()),
        attr_fn=lambda c: _meal_attributes(c.ordered_meal(_today())),
    ),
    MensaMaxSensorDescription(
        key="meal_tomorrow",
        translation_key="meal_tomorrow",
        value_fn=lambda c: _meal_state(c, c.ordered_meal(_tomorrow()), _tomorrow()),
        attr_fn=lambda c: _meal_attributes(c.ordered_meal(_tomorrow())),
    ),
    MensaMaxSensorDescription(
        key="next_meal",
        translation_key="next_meal",
        value_fn=lambda c: _meal_state(c, _next_meal(c), None),
        attr_fn=lambda c: _meal_attributes(_next_meal(c)),
    ),
    MensaMaxSensorDescription(
        key="pickup_time",
        translation_key="pickup_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: (
            pickup.issued_at if (pickup := c.data.pickups.get(_today())) else None
        ),
    ),
    MensaMaxSensorDescription(
        key="cancel_deadline_today",
        translation_key="cancel_deadline_today",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: (
            meal.cancel_deadline if (meal := c.ordered_meal(_today())) else None
        ),
    ),
    MensaMaxSensorDescription(
        key="order_deadline",
        translation_key="order_deadline",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c: nxt[0] if (nxt := _next_order_deadline(c)) else None,
        attr_fn=lambda c: (
            {"date": nxt[1].isoformat()} if (nxt := _next_order_deadline(c)) else {}
        ),
    ),
    MensaMaxSensorDescription(
        key="pickup_average",
        translation_key="pickup_average",
        value_fn=lambda c: _pickup_stats(c)["average"],
        attr_fn=lambda c: _pickup_stats(c)["attributes"],
    ),
    MensaMaxSensorDescription(
        key="not_picked_up",
        translation_key="not_picked_up",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(_pickup_stats(c)["missed"]),
        attr_fn=lambda c: {"dates": _pickup_stats(c)["missed"]},
    ),
    MensaMaxSensorDescription(
        key="meals_this_month",
        translation_key="meals_this_month",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: sum(
            1 for b in c.bookings_in_month(_today()) if b.type == "MENU"
        ),
    ),
    MensaMaxSensorDescription(
        key="dishes",
        translation_key="dishes",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(c.dishes),
        attr_fn=_dish_attributes,
    ),
    MensaMaxSensorDescription(
        key="month_costs",
        translation_key="month_costs",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        suggested_display_precision=2,
        value_fn=_month_costs,
    ),
    MensaMaxSensorDescription(
        key="last_deposit",
        translation_key="last_deposit",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: abs(dep.amount) if (dep := _last_deposit(c)) else None,
        attr_fn=lambda c: (
            {"date": dep.day.isoformat(), "purpose": dep.purpose}
            if (dep := _last_deposit(c))
            else {}
        ),
    ),
    MensaMaxSensorDescription(
        key="unread_messages",
        translation_key="unread_messages",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: c.data.account.unread_messages,
    ),
    MensaMaxSensorDescription(
        key="latest_message",
        translation_key="latest_message",
        value_fn=lambda c: (
            _short(msg.title or msg.text) if (msg := c.latest_message) else None
        ),
        attr_fn=lambda c: (
            {
                "message_id": msg.id,
                "title": msg.title,
                "text": msg.text[:MAX_TEXT],
                "created": msg.created.isoformat() if msg.created else None,
                "read": msg.read is not None,
                "routine": c.novelty.is_routine(msg),
                "new_text": "\n".join(c.novelty.new_sentences(msg))[:MAX_TEXT],
                "recent": [
                    {
                        "id": m.id,
                        "title": m.title,
                        "created": m.created.isoformat() if m.created else None,
                        "routine": c.novelty.is_routine(m),
                    }
                    for m in c.recent_messages()
                ],
            }
            if (msg := c.latest_message)
            else {}
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        MensaMaxSensor(coordinator, description) for description in SENSORS
    )


class MensaMaxSensor(MensaMaxEntity, SensorEntity):
    """A MensaMax sensor."""

    entity_description: MensaMaxSensorDescription
    _unrecorded_attributes = frozenset(
        {
            "text",
            "starters",
            "main_courses",
            "desserts",
            "purpose",
            "history",
            "dates",
            "dishes",
            "rated",
        }
    )

    @property
    def native_value(self) -> StateType | datetime:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra attributes."""
        return self.entity_description.attr_fn(self.coordinator)
