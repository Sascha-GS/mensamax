"""Data update coordinator of the MensaMax integration."""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
import difflib
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.storage import Store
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
    DISH_HISTORY_DAYS,
    DOMAIN,
    EVENT_MEAL_PICKED_UP,
    EVENT_NEW_MESSAGE,
    HISTORY_WEEKS,
    MESSAGES_KEPT,
    PLAN_DAYS_AFTER,
    PLAN_DAYS_BEFORE,
    SLOW_UPDATE_EVERY,
    UPDATE_INTERVAL,
    VIEW_WEEKS_AHEAD,
)

_LOGGER = logging.getLogger(__name__)

type MensaMaxConfigEntry = ConfigEntry[MensaMaxCoordinator]

STORAGE_VERSION = 1
MAX_STARS = 5


@dataclass(slots=True)
class DishStats:
    """How often a dish was offered and ordered, and its own rating."""

    dish_id: int
    name: str
    offered: int = 0
    ordered: int = 0
    picked_up: int = 0
    last_offered: date | None = None
    last_ordered: date | None = None
    next_offered: date | None = None
    rating: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the stats as a JSON-serialisable dict."""
        return {
            "dish_id": self.dish_id,
            "name": self.name,
            "offered": self.offered,
            "ordered": self.ordered,
            "picked_up": self.picked_up,
            "last_offered": self.last_offered.isoformat()
            if self.last_offered
            else None,
            "last_ordered": self.last_ordered.isoformat()
            if self.last_ordered
            else None,
            "next_offered": self.next_offered.isoformat()
            if self.next_offered
            else None,
            "rating": self.rating,
        }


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
        self.novelty = MessageNovelty()
        self._history: dict[date, Pickup] = {}
        self._history_day: date | None = None
        self._past_days: dict[date, MealDay] = {}
        self.view_offset = 0
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.ratings"
        )
        self.ratings: dict[str, dict[str, Any]] = {}
        self.dishes: dict[int, DishStats] = {}

    async def async_load_ratings(self) -> None:
        """Load the stored ratings."""
        stored = await self._store.async_load() or {}
        self.ratings = dict(stored.get("ratings", {}))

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
                # A year of menu plans for the dish statistics (one request).
                self._past_days = await self.client.get_meal_plan(
                    today - timedelta(days=DISH_HISTORY_DAYS), start - timedelta(days=1)
                )
                self._history, self._history_day = history, today
            pickups = {**self._history, **await self.client.get_pickups(today)}
            if slow or previous is None:
                messages = await self.client.get_messages()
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
        self.novelty.update(data.messages)
        self._fire_events(previous, data)
        self.dishes = self._dish_stats(data)
        return data

    # -- dishes and ratings ------------------------------------------------

    def view_monday(self) -> date:
        """Return the Monday of the week shown by the week plan entities."""
        today = dt_util.now().date()
        return (
            today - timedelta(days=today.weekday()) + timedelta(weeks=self.view_offset)
        )

    def weeks_planned(self) -> int:
        """Return how many weeks ahead the portal already offers meals."""
        today = dt_util.now().date()
        monday = today - timedelta(days=today.weekday())
        offered = [
            day
            for day, meal_day in (self.data.days if self.data else {}).items()
            if meal_day.meals and day >= monday
        ]
        if not offered:
            return 1
        return max(1, min(VIEW_WEEKS_AHEAD, (max(offered) - monday).days // 7))

    def set_view_offset(self, offset: int) -> None:
        """Show another week in the week plan entities."""
        self.view_offset = offset
        self.async_update_listeners()

    def meal_day(self, day: date) -> MealDay | None:
        """Return a day of the menu plan from the past year or the coming weeks."""
        return self._all_days().get(day)

    def _all_days(self, data: MensaMaxData | None = None) -> dict[date, MealDay]:
        data = data or self.data
        return {**self._past_days, **(data.days if data else {})}

    def _dish_stats(self, data: MensaMaxData) -> dict[int, DishStats]:
        today = dt_util.now().date()
        stats: dict[int, DishStats] = {}
        for day, meal_day in sorted(self._all_days(data).items()):
            for meal in meal_day.meals:
                if meal.dish_id is None:
                    continue
                dish = stats.setdefault(
                    meal.dish_id, DishStats(meal.dish_id, meal.title)
                )
                if day > today:
                    dish.next_offered = dish.next_offered or day
                    continue
                dish.offered += 1
                dish.last_offered = day
                if meal.ordered:
                    dish.ordered += 1
                    dish.last_ordered = day
                    dish.picked_up += 1 if meal.picked_up else 0
        for dish in stats.values():
            dish.rating = self.rating(dish.dish_id)
        return stats

    def rating(self, dish_id: int | None) -> int | None:
        """Return the own rating of a dish."""
        if dish_id is None:
            return None
        entry = self.ratings.get(str(dish_id))
        return int(entry["stars"]) if entry else None

    def was_picked_up(self, meal: Meal) -> bool:
        """Return True if the meal was handed out."""
        if meal.picked_up:
            return True
        pickup = self.data.pickups.get(meal.day) if self.data else None
        return bool(pickup and pickup.issued_at and pickup.menu_id in (0, meal.id))

    def last_eaten_meal(self) -> Meal | None:
        """Return the most recent ordered meal up to today.

        Pickups show up in the portal with a long delay, so a meal counts
        as eaten once its day has come.
        """
        today = dt_util.now().date()
        days = self._all_days()
        for day in sorted((d for d in days if d <= today), reverse=True):
            if days[day].ordered_meals:
                return days[day].ordered_meals[0]
        return None

    async def async_rate(self, meal: Meal, stars: int) -> None:
        """Store (or with 0 remove) the own rating of a meal's dish."""
        if meal.dish_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_dish"
            )
        if stars <= 0:
            self.ratings.pop(str(meal.dish_id), None)
        else:
            self.ratings[str(meal.dish_id)] = {
                "stars": min(stars, MAX_STARS),
                "name": meal.title,
                "rated": dt_util.now().isoformat(),
            }
        await self._store.async_save({"ratings": self.ratings})
        if dish := self.dishes.get(meal.dish_id):
            dish.rating = self.rating(meal.dish_id)
        self.async_update_listeners()

    async def async_meal_for_rating(self, day: date, menu: int | None) -> Meal:
        """Return the ordered meal of a day to rate (optionally a given menu)."""
        days = self._all_days()
        meal_day = days.get(day) or (await self.async_get_days(day, day)).get(day)
        if meal_day is None or not meal_day.ordered_meals:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="nothing_ordered",
                translation_placeholders={"date": day.isoformat()},
            )
        meal = next(
            (m for m in meal_day.ordered_meals if menu in (None, m.position)), None
        )
        if meal is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="nothing_ordered",
                translation_placeholders={"date": day.isoformat()},
            )
        if day > dt_util.now().date():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_served_yet",
                translation_placeholders={"date": day.isoformat()},
            )
        return meal

    def _fire_events(self, previous: MensaMaxData | None, data: MensaMaxData) -> None:
        ids = {message.id for message in data.messages}
        if self._seen_message_ids is None:
            self._seen_message_ids = ids
        else:
            for message in sorted(
                data.messages,
                key=lambda m: (m.created or datetime.min.astimezone(), m.id),
            ):
                if message.id in self._seen_message_ids:
                    continue
                self.hass.bus.async_fire(
                    EVENT_NEW_MESSAGE,
                    {
                        "config_entry_id": self.config_entry.entry_id,
                        "message_id": message.id,
                        "title": message.title,
                        "text": message.text,
                        "created": (
                            message.created.isoformat() if message.created else None
                        ),
                        "routine": self.novelty.is_routine(message),
                        "new_text": "\n".join(self.novelty.new_sentences(message)),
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

    def recent_messages(self, count: int = MESSAGES_KEPT) -> list[Message]:
        """Return the newest messages."""
        return self.data.messages[:count] if self.data else []

    def message_as_dict(self, message: Message) -> dict[str, Any]:
        """Return a message as a dictionary."""
        return {
            "id": message.id,
            "title": message.title,
            "text": message.text,
            "created": message.created.isoformat() if message.created else None,
            "read": message.read is not None,
            "routine": self.novelty.is_routine(message),
            "new_text": "\n".join(self.novelty.new_sentences(message)),
        }

    def find_messages(
        self, search: str | None, limit: int, only_special: bool
    ) -> list[Message]:
        """Return messages matching a search term, newest first."""
        needle = search.casefold().strip() if search else ""
        found = [
            message
            for message in (self.data.messages if self.data else [])
            if (not needle or needle in f"{message.title}\n{message.text}".casefold())
            and not (only_special and self.novelty.is_routine(message))
        ]
        return found[:limit]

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
        try:
            check = (await self.client.get_meal_plan(day, day)).get(day)
        except MensaMaxError:
            return meal
        if check and any(m.id == meal.id for m in check.ordered_meals):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="order_refused",
                translation_placeholders={
                    "error": "the portal accepted the request, "
                    "but the meal is still ordered"
                },
            )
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


_TAG = re.compile(r"<[^>]+>")
_NOISE = re.compile(r"[\W\d_]+")
_SPLIT = re.compile(r"(?<=[.!?])\s+|\r?\n")
MIN_SENTENCE_WORDS = 4
SIMILAR_SENTENCE = 0.85


def message_sentences(message: Message) -> list[tuple[str, str]]:
    """Return the sentences of a message as (text, normalized text).

    Normalizing drops markup, numbers, punctuation and case, so a reminder
    whose dates change every week keeps the same sentences. Short lines such
    as greetings are left out.
    """
    text = _TAG.sub("\n", message.text).replace("&nbsp;", " ")
    found = []
    for part in [message.title, *_SPLIT.split(text)]:
        normalized = " ".join(_NOISE.sub(" ", part.casefold()).split())
        if len(normalized.split()) >= MIN_SENTENCE_WORDS:
            found.append((part.strip(), normalized))
    if not found:
        # A short message counts as one sentence, however short.
        whole = f"{message.title}\n{_TAG.sub(' ', message.text)}".strip()
        if normalized := " ".join(_NOISE.sub(" ", whole.casefold()).split()):
            found.append((whole, normalized))
    return found


def _is_known(sentence: str, known: set[str]) -> bool:
    if sentence in known:
        return True
    matcher = difflib.SequenceMatcher(None, "", sentence, autojunk=False)
    for other in known:
        matcher.set_seq1(other)
        if (
            matcher.real_quick_ratio() >= SIMILAR_SENTENCE
            and matcher.quick_ratio() >= SIMILAR_SENTENCE
            and matcher.ratio() >= SIMILAR_SENTENCE
        ):
            return True
    return False


class MessageNovelty:
    """Find out what is new in a message compared with the earlier ones."""

    def __init__(self) -> None:
        """Start without known sentences."""
        self._known: set[str] = set()
        self._new: dict[int, list[str]] = {}

    def update(self, messages: list[Message]) -> None:
        """Look at the messages not seen yet, oldest first."""
        for message in sorted(
            messages, key=lambda m: (m.created or datetime.min.astimezone(), m.id)
        ):
            if message.id in self._new:
                continue
            sentences = message_sentences(message)
            self._new[message.id] = [
                text
                for text, normalized in sentences
                if not _is_known(normalized, self._known)
            ]
            self._known.update(normalized for _, normalized in sentences)

    def new_sentences(self, message: Message) -> list[str]:
        """Return the sentences no earlier message contained."""
        return self._new.get(message.id, [])

    def is_routine(self, message: Message) -> bool:
        """Return whether every sentence was in an earlier message."""
        return message.id in self._new and not self._new[message.id]
