"""Fixtures for the MensaMax tests."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mensamax.api import (
    Account,
    Balance,
    Booking,
    Meal,
    MealDay,
    Message,
    Pickup,
)
from custom_components.mensamax.const import (
    CONF_FACILITY,
    CONF_HOST,
    CONF_PROJECT,
    DOMAIN,
)

ENTRY_DATA = {
    CONF_HOST: "mensahome.de",
    CONF_PROJECT: "GS124",
    CONF_FACILITY: "Schule",
    CONF_USERNAME: "kind",
    CONF_PASSWORD: "geheim",
}
UNIQUE_ID = "mensahome.de_gs124_4711"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable the custom integration."""
    return


# Spaghetti comes again in eight days (as "Fisch" would otherwise).
DISH_IDS = {
    "Spaghetti": 900,
    "Falafel": 901,
    "Hähnchen": 902,
    "Auflauf": 903,
    "Fisch": 900,
    "Knödel": 905,
}


def make_meal(
    meal_id: int,
    day,
    position: int,
    title: str,
    *,
    ordered: bool = False,
    picked_up: bool = False,
    order_deadline: datetime | None = None,
    cancel_deadline: datetime | None = None,
) -> Meal:
    """Build a meal."""
    return Meal(
        id=meal_id,
        day=day,
        menu_name=f"Menü {position}",
        position=position,
        starters=[],
        main_courses=[title],
        desserts=["Pudding"] if position == 1 else [],
        vegetarian=position == 2,
        price=3.8,
        max_quantity=1,
        ordered_quantity=1 if ordered else 0,
        issued_quantity=1 if picked_up else 0,
        order_deadline=order_deadline,
        cancel_deadline=cancel_deadline,
        dish_id=DISH_IDS.get(title),
    )


def build_plan() -> dict:
    """Return a plan: today ordered + picked up, tomorrow ordered, in 8 days open."""
    now = dt_util.now()
    today = now.date()
    later = today + timedelta(days=8)
    tomorrow = today + timedelta(days=1)
    future = now + timedelta(days=2)
    return {
        today: MealDay(
            today,
            [
                make_meal(1, today, 1, "Spaghetti", ordered=True, picked_up=True),
                make_meal(2, today, 2, "Falafel"),
            ],
            None,
            True,
            True,
        ),
        tomorrow: MealDay(
            tomorrow,
            [
                make_meal(
                    3,
                    tomorrow,
                    1,
                    "Hähnchen",
                    ordered=True,
                    cancel_deadline=now + timedelta(hours=20),
                ),
                make_meal(4, tomorrow, 2, "Auflauf"),
            ],
            None,
            True,
            True,
        ),
        later: MealDay(
            later,
            [
                make_meal(5, later, 1, "Fisch", order_deadline=future),
                make_meal(6, later, 2, "Knödel", order_deadline=future),
            ],
            None,
            True,
            True,
        ),
    }


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the MensaMax client."""
    now = dt_util.now()
    with patch(
        "custom_components.mensamax.MensaMaxClient", autospec=True
    ) as client_cls:
        client = client_cls.return_value
        client.person_id = "4711"
        client.login = AsyncMock()
        client.get_account = AsyncMock(
            return_value=(
                Account(person_id="4711", first_name="Max", unread_messages=2),
                Balance(current=60.6, including_orders=41.6),
            )
        )
        cancelled: set[int] = set()

        def plan(start, end) -> dict:
            days = build_plan()
            for day in days.values():
                day.meals[:] = [
                    replace(meal, ordered_quantity=0) if meal.id in cancelled else meal
                    for meal in day.meals
                ]
            return days

        async def cancel(meal_id: int, quantity: int = 1) -> None:
            cancelled.add(meal_id)

        client.cancelled = cancelled
        client.get_meal_plan = AsyncMock(side_effect=plan)
        client.get_pickups = AsyncMock(
            return_value={
                now.date(): Pickup(
                    menu_id=1, day=now.date(), issued_at=now.replace(hour=12, minute=53)
                )
            }
        )
        client.get_messages = AsyncMock(
            return_value=[
                Message(1, "Ferien", "Die Mensa ist geschlossen.", now, None),
            ]
        )
        client.get_bookings = AsyncMock(
            return_value=[
                Booking(now.date(), -3.8, "MENU", "Essen"),
                Booking(now.date(), 80.0, "DEPOSIT", "Überweisung"),
            ]
        )
        client.order_meal = AsyncMock()
        client.cancel_meal = AsyncMock(side_effect=cancel)
        client.mark_message_read = AsyncMock()
        yield client


@pytest.fixture
def mock_entry() -> MockConfigEntry:
    """Return a config entry."""
    return MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id=UNIQUE_ID, title="Max"
    )
