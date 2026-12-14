"""Assist intents of the MensaMax integration.

The sentences live in ``custom_sentences/<language>/mensamax.yaml`` in the
Home Assistant configuration folder (see README). Orders and cancellations
need a second sentence to confirm them, so a misheard command does not cost
money.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .api import Meal, MealDay
from .const import DOMAIN
from .coordinator import MensaMaxCoordinator

INTENT_GET_MENU = "MensaMaxGetMenu"
INTENT_GET_BALANCE = "MensaMaxGetBalance"
INTENT_ORDER = "MensaMaxOrder"
INTENT_CANCEL = "MensaMaxCancel"
INTENT_CONFIRM = "MensaMaxConfirm"

PENDING_TIMEOUT = timedelta(minutes=2)
DATA_PENDING = f"{DOMAIN}_pending_action"

WEEKDAYS = {
    "montag": 0, "monday": 0,
    "dienstag": 1, "tuesday": 1,
    "mittwoch": 2, "wednesday": 2,
    "donnerstag": 3, "thursday": 3,
    "freitag": 4, "friday": 4,
    "samstag": 5, "saturday": 5,
    "sonntag": 6, "sunday": 6,
}  # fmt: skip
WEEKDAY_NAMES_DE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]  # fmt: skip


@dataclass(slots=True)
class PendingAction:
    """An order or cancellation waiting for confirmation."""

    kind: Literal["order", "cancel"]
    coordinator: MensaMaxCoordinator
    day: date
    menu: int
    expires: datetime


def resolve_day(value: str | None, today: date) -> date:
    """Turn a spoken day (heute, morgen, Montag, …) into a date."""
    text = (value or "heute").strip().lower()
    for prefix in ("am ", "für ", "fuer ", "on ", "for "):
        text = text.removeprefix(prefix)
    if text in ("heute", "today"):
        return today
    if text in ("morgen", "tomorrow"):
        return today + timedelta(days=1)
    if text in ("übermorgen", "uebermorgen", "day after tomorrow"):
        return today + timedelta(days=2)
    if text.startswith(("nächste", "naechste", "next ")):
        weekday = WEEKDAYS.get(text.split()[-1])
        if weekday is not None:
            next_monday = today + timedelta(days=7 - today.weekday())
            return next_monday + timedelta(days=weekday)
    weekday = WEEKDAYS.get(text)
    if weekday is None:
        raise intent.IntentHandleError(f"Unbekannter Tag: {value}")
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def _day_name(day: date, today: date) -> str:
    if day == today:
        return "heute"
    if day == today + timedelta(days=1):
        return "morgen"
    return f"am {WEEKDAY_NAMES_DE[day.weekday()]}, {day.day}.{day.month}."


def _price(meal: Meal) -> str:
    return f" für {meal.price:.2f} Euro".replace(".", ",") if meal.price else ""


def _coordinator(hass: HomeAssistant) -> MensaMaxCoordinator:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise intent.IntentHandleError("MensaMax ist nicht eingerichtet")


def _slot(intent_obj: intent.Intent, name: str) -> str | None:
    slot = intent_obj.slots.get(name)
    return str(slot["value"]) if slot and slot.get("value") is not None else None


async def _error_text(hass: HomeAssistant, err: HomeAssistantError) -> str:
    """Return the error message in the language of Home Assistant."""
    if err.translation_domain and err.translation_key:
        translations = await async_get_translations(
            hass, hass.config.language, "exceptions", [err.translation_domain]
        )
        key = (
            f"component.{err.translation_domain}.exceptions."
            f"{err.translation_key}.message"
        )
        if template := translations.get(key):
            try:
                return template.format(**(err.translation_placeholders or {}))
            except (KeyError, IndexError):
                return template
    return str(err)


def _respond(intent_obj: intent.Intent, text: str) -> intent.IntentResponse:
    response = intent_obj.create_response()
    response.async_set_speech(text)
    return response


class GetMenuHandler(intent.IntentHandler):
    """Tell the menu of a day and what is ordered."""

    intent_type = INTENT_GET_MENU
    description = "Tells the school menu of a day"
    slot_schema = {vol.Optional("day"): str}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        coordinator = _coordinator(intent_obj.hass)
        today = dt_util.now().date()
        day = resolve_day(_slot(intent_obj, "day"), today)
        days = await coordinator.async_get_days(day, day)
        meal_day: MealDay | None = days.get(day)
        when = _day_name(day, today)
        if meal_day is None or not meal_day.meals:
            text = f"{when.capitalize()} gibt es kein Essen in der Mensa."
            if meal_day and meal_day.message:
                text += f" {meal_day.message}"
            return _respond(intent_obj, text)
        if ordered := meal_day.ordered_meals:
            meal = ordered[0]
            text = f"{when.capitalize()} ist {meal.menu_name} bestellt: {meal.title}."
            if meal.picked_up:
                text += " Das Essen wurde schon abgeholt."
            return _respond(intent_obj, text)
        options = "; ".join(f"{m.menu_name}: {m.title}" for m in meal_day.meals)
        return _respond(
            intent_obj,
            f"{when.capitalize()} ist nichts bestellt. Angeboten wird {options}.",
        )


class GetBalanceHandler(intent.IntentHandler):
    """Tell the balance."""

    intent_type = INTENT_GET_BALANCE
    description = "Tells the balance of the school meal account"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        coordinator = _coordinator(intent_obj.hass)
        balance = coordinator.data.balance
        if balance.current is None:
            return _respond(intent_obj, "Der Kontostand ist gerade nicht bekannt.")
        text = f"Der Kontostand beträgt {balance.current:.2f} Euro".replace(".", ",")
        if balance.including_orders is not None:
            text += (
                f", nach allen Bestellungen {balance.including_orders:.2f} Euro"
            ).replace(".", ",")
        return _respond(intent_obj, text + ".")


class _PendingHandler(intent.IntentHandler):
    """Base for intents that store an action to confirm."""

    def _store(self, intent_obj: intent.Intent, action: PendingAction) -> None:
        intent_obj.hass.data[DATA_PENDING] = action


class OrderHandler(_PendingHandler):
    """Prepare an order and ask for confirmation."""

    intent_type = INTENT_ORDER
    description = "Prepares a school meal order that has to be confirmed"
    slot_schema = {vol.Required("menu"): vol.Coerce(int), vol.Optional("day"): str}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        coordinator = _coordinator(intent_obj.hass)
        today = dt_util.now().date()
        day = resolve_day(_slot(intent_obj, "day") or "morgen", today)
        menu = int(_slot(intent_obj, "menu") or 0)
        try:
            meal = await coordinator.async_find_meal(day, menu)
        except HomeAssistantError:
            return _respond(
                intent_obj,
                f"{_day_name(day, today).capitalize()} gibt es kein Menü {menu}.",
            )
        self._store(
            intent_obj,
            PendingAction(
                "order", coordinator, day, menu, dt_util.now() + PENDING_TIMEOUT
            ),
        )
        return _respond(
            intent_obj,
            f"{meal.menu_name} {_day_name(day, today)}: {meal.title}{_price(meal)}. "
            "Sag „Mensa bestätigen“, um zu bestellen.",
        )


class CancelHandler(_PendingHandler):
    """Prepare a cancellation and ask for confirmation."""

    intent_type = INTENT_CANCEL
    description = "Prepares cancelling a school meal order that has to be confirmed"
    slot_schema = {vol.Optional("day"): str}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        coordinator = _coordinator(intent_obj.hass)
        today = dt_util.now().date()
        day = resolve_day(_slot(intent_obj, "day"), today)
        days = await coordinator.async_get_days(day, day)
        meal_day = days.get(day)
        if not meal_day or not meal_day.ordered_meals:
            return _respond(
                intent_obj, f"{_day_name(day, today).capitalize()} ist nichts bestellt."
            )
        meal = meal_day.ordered_meals[0]
        self._store(
            intent_obj,
            PendingAction(
                "cancel",
                coordinator,
                day,
                meal.position,
                dt_util.now() + PENDING_TIMEOUT,
            ),
        )
        return _respond(
            intent_obj,
            f"{meal.menu_name} {_day_name(day, today)} stornieren: {meal.title}. "
            "Sag „Mensa bestätigen“, um zu stornieren.",
        )


class ConfirmHandler(intent.IntentHandler):
    """Run the pending order or cancellation."""

    intent_type = INTENT_CONFIRM
    description = "Confirms a prepared school meal order or cancellation"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        action: PendingAction | None = intent_obj.hass.data.pop(DATA_PENDING, None)
        if action is None or dt_util.now() > action.expires:
            return _respond(intent_obj, "Es gibt nichts zu bestätigen.")
        today = dt_util.now().date()
        when = _day_name(action.day, today)
        try:
            if action.kind == "order":
                meal = await action.coordinator.async_order(action.day, action.menu)
                return _respond(intent_obj, f"Bestellt: {meal.menu_name} {when}.")
            meal = await action.coordinator.async_cancel(action.day)
            return _respond(intent_obj, f"Storniert: {meal.menu_name} {when}.")
        except HomeAssistantError as err:
            reason = await _error_text(intent_obj.hass, err)
            return _respond(intent_obj, f"Das hat nicht geklappt: {reason}")


@callback
def async_setup_intents(hass: HomeAssistant) -> None:
    """Register the intents."""
    for handler in (
        GetMenuHandler(),
        GetBalanceHandler(),
        OrderHandler(),
        CancelHandler(),
        ConfirmHandler(),
    ):
        intent.async_register(hass, handler)
