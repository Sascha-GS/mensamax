"""Tests of setup, entities, actions and intents."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, intent
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mensamax.api import MensaMaxAuthError, MensaMaxConnectionError
from custom_components.mensamax.const import DOMAIN
from custom_components.mensamax.intents import resolve_day


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, platform: str, key: str):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        platform, DOMAIN, f"mensahome.de_gs124_4711_{key}"
    )
    assert entity_id, key
    return hass.states.get(entity_id)


async def test_setup_and_entities(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """All entities get their values."""
    await _setup(hass, mock_entry)
    assert mock_entry.state is ConfigEntryState.LOADED

    assert _state(hass, "sensor", "balance").state == "60.6"
    assert _state(hass, "sensor", "balance_including_orders").state == "41.6"
    meal = _state(hass, "sensor", "meal_today")
    assert meal.state == "Spaghetti"
    assert meal.attributes["picked_up"] is True
    assert _state(hass, "sensor", "next_meal").state == "Hähnchen"
    assert _state(hass, "sensor", "pickup_time").state != "unknown"
    assert _state(hass, "sensor", "order_deadline").attributes["date"]
    assert _state(hass, "sensor", "month_costs").state == "3.8"
    assert _state(hass, "sensor", "last_deposit").state == "80.0"
    assert _state(hass, "sensor", "unread_messages").state == "2"
    message = _state(hass, "sensor", "latest_message")
    assert message.state == "Ferien"
    assert message.attributes["message_id"] == 1
    assert _state(hass, "binary_sensor", "ordered_today").state == "on"
    assert _state(hass, "binary_sensor", "picked_up_today").state == "on"
    assert _state(hass, "binary_sensor", "low_balance").state == "off"
    assert (
        _state(hass, "calendar", "orders").attributes["message"].startswith("Spaghetti")
    )
    assert (
        _state(hass, "calendar", "menu_plan").attributes["message"].startswith("Menü 1")
    )

    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (MensaMaxAuthError("x"), ConfigEntryState.SETUP_ERROR),
        (MensaMaxConnectionError("x"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_entry: MockConfigEntry,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """Login problems lead to reauth or retry."""
    mock_client.login.side_effect = error
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is state


async def test_order_and_cancel(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """Orders and cancellations check the rules and call the client."""
    await _setup(hass, mock_entry)
    today = dt_util.now().date()
    later = today + timedelta(days=8)

    result = await hass.services.async_call(
        DOMAIN,
        "order_meal",
        {"config_entry_id": mock_entry.entry_id, "date": later.isoformat(), "menu": 2},
        blocking=True,
        return_response=True,
    )
    mock_client.order_meal.assert_awaited_once_with(6)
    assert result["ordered"] is True

    # Another menu is already ordered for tomorrow.
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {
                "config_entry_id": mock_entry.entry_id,
                "date": (today + timedelta(days=1)).isoformat(),
                "menu": 2,
            },
            blocking=True,
        )
    assert err.value.translation_key == "other_menu_ordered"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {
                "config_entry_id": mock_entry.entry_id,
                "date": later.isoformat(),
                "menu": 7,
            },
            blocking=True,
        )
    assert err.value.translation_key == "unknown_menu"

    await hass.services.async_call(
        DOMAIN,
        "cancel_meal",
        {
            "config_entry_id": mock_entry.entry_id,
            "date": (today + timedelta(days=1)).isoformat(),
        },
        blocking=True,
    )
    mock_client.cancel_meal.assert_awaited_once_with(3, 1)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "cancel_meal",
            {"config_entry_id": mock_entry.entry_id, "date": later.isoformat()},
            blocking=True,
        )
    assert err.value.translation_key == "nothing_ordered"


async def test_order_deadline(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Orders after the deadline are refused."""
    await _setup(hass, mock_entry)
    later = dt_util.now().date() + timedelta(days=8)
    freezer.tick(timedelta(days=3))
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {
                "config_entry_id": mock_entry.entry_id,
                "date": later.isoformat(),
                "menu": 1,
            },
            blocking=True,
        )
    assert err.value.translation_key == "order_deadline_passed"
    mock_client.order_meal.assert_not_awaited()


async def test_get_menu_and_messages(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """The menu can be read and messages marked as read."""
    await _setup(hass, mock_entry)
    today = dt_util.now().date()
    result = await hass.services.async_call(
        DOMAIN,
        "get_menu",
        {"config_entry_id": mock_entry.entry_id, "start": today.isoformat()},
        blocking=True,
        return_response=True,
    )
    assert [m["main_courses"] for m in result["days"][0]["meals"]] == [
        ["Spaghetti"],
        ["Falafel"],
    ]
    await hass.services.async_call(
        DOMAIN,
        "mark_message_read",
        {"config_entry_id": mock_entry.entry_id, "message_id": 1},
        blocking=True,
    )
    mock_client.mark_message_read.assert_awaited_once_with(1)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "get_menu",
            {"config_entry_id": "nope", "start": today.isoformat()},
            blocking=True,
            return_response=True,
        )


async def test_intents(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Assist can read the menu and order only after confirmation."""
    freezer.move_to("2027-01-05 09:00:00+01:00")  # a Tuesday
    await _setup(hass, mock_entry)

    response = await intent.async_handle(hass, "test", "MensaMaxGetMenu", {})
    assert "Spaghetti" in response.speech["plain"]["speech"]

    response = await intent.async_handle(hass, "test", "MensaMaxGetBalance", {})
    assert "60,60" in response.speech["plain"]["speech"]

    later = dt_util.now().date() + timedelta(days=8)
    weekday = [
        "montag",
        "dienstag",
        "mittwoch",
        "donnerstag",
        "freitag",
        "samstag",
        "sonntag",
    ][later.weekday()]
    response = await intent.async_handle(
        hass,
        "test",
        "MensaMaxOrder",
        {"menu": {"value": 2}, "day": {"value": f"nächster {weekday}"}},
    )
    assert "Knödel" in response.speech["plain"]["speech"]
    mock_client.order_meal.assert_not_awaited()

    response = await intent.async_handle(hass, "test", "MensaMaxConfirm", {})
    assert response.speech["plain"]["speech"].startswith("Bestellt")
    mock_client.order_meal.assert_awaited_once_with(6)

    response = await intent.async_handle(hass, "test", "MensaMaxConfirm", {})
    assert "nichts zu bestätigen" in response.speech["plain"]["speech"]


def test_resolve_day() -> None:
    """Spoken days become dates."""
    monday = dt_util.parse_date("2027-01-11")
    assert resolve_day("heute", monday) == monday
    assert resolve_day("morgen", monday) == monday + timedelta(days=1)
    assert resolve_day("freitag", monday) == monday + timedelta(days=4)
    assert resolve_day("montag", monday) == monday
    assert resolve_day("nächster montag", monday) == monday + timedelta(days=7)
    with pytest.raises(intent.IntentHandleError):
        resolve_day("irgendwann", monday)


async def test_diagnostics_events_calendar(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Diagnostics are redacted, events fire, the calendar lists meals."""
    from datetime import datetime

    from custom_components.mensamax.api import Message
    from custom_components.mensamax.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    await _setup(hass, mock_entry)
    diag = await async_get_config_entry_diagnostics(hass, mock_entry)
    assert diag["entry"]["data"]["password"] == "**REDACTED**"
    assert diag["data"]["account"]["first_name"] == "**REDACTED**"

    events = []
    hass.bus.async_listen("mensamax_new_message", events.append)
    now = dt_util.now()
    mock_client.get_messages.return_value = [
        Message(2, "Neu", "Text", now, None),
        Message(1, "Ferien", "Die Mensa ist geschlossen.", now, None),
    ]
    coordinator = mock_entry.runtime_data
    coordinator._force_slow = True
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["message_id"] for e in events] == [2]
    assert events[0].data["routine"] is False

    # A weekly reminder that only differs in dates and small words is
    # routine, one with an extra sentence is not.
    earlier = now - timedelta(days=7)
    mock_client.get_messages.return_value = [
        Message(
            5,
            "Erinnerung!",
            "Bitte denken Sie an die Bestellfrist bis 11.01. Ab Januar gelten neue Preise.",
            now,
            None,
        ),
        Message(
            4,
            "Erinnerung!",
            "<p>Bitte denken Sie an die Bestellfrist bis 11.01.!</p>",
            now,
            None,
        ),
        Message(
            3,
            "Erinnerung!",
            "Bitte denken Sie an die komplette Bestellfrist bis 04.01.",
            earlier,
            None,
        ),
        Message(1, "Ferien", "Die Mensa ist geschlossen.", earlier, None),
    ]
    coordinator._force_slow = True
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    routine = {e.data["message_id"]: e.data["routine"] for e in events[1:]}
    assert routine == {3: False, 4: True, 5: False}
    new_text = {e.data["message_id"]: e.data["new_text"] for e in events}
    assert new_text[5] == "Ab Januar gelten neue Preise."
    assert new_text[4] == ""

    response = await hass.services.async_call(
        DOMAIN,
        "get_messages",
        {"config_entry_id": mock_entry.entry_id, "search": "bestellfrist", "limit": 5},
        blocking=True,
        return_response=True,
    )
    assert [m["id"] for m in response["messages"]] == [5, 4, 3]
    response = await hass.services.async_call(
        DOMAIN,
        "get_messages",
        {"config_entry_id": mock_entry.entry_id, "only_special": True},
        blocking=True,
        return_response=True,
    )
    assert [m["id"] for m in response["messages"]] == [5, 3, 1]
    latest = hass.states.get("sensor.matteo_neueste_mitteilung") or next(
        s for s in hass.states.async_all("sensor") if "recent" in s.attributes
    )
    assert [m["id"] for m in latest.attributes["recent"]] == [5, 4, 3, 1]

    calendar = er.async_get(hass).async_get_entity_id(
        "calendar", DOMAIN, "mensahome.de_gs124_4711_menu_plan"
    )
    start = datetime.combine(now.date(), datetime.min.time()).astimezone()
    result = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "start_date_time": start, "duration": {"days": 60}},
        blocking=True,
        return_response=True,
    )
    assert len(result[calendar]["events"]) == 6


async def test_pickup_event_and_update_failure(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """The pick-up event fires once; failures make entities unavailable."""
    from custom_components.mensamax.api import MealDay

    from .conftest import build_plan

    plan = build_plan()
    today = dt_util.now().date()
    for meal in plan[today].meals:
        meal.issued_quantity = 0
    mock_client.get_meal_plan.side_effect = lambda s, e: plan
    await _setup(hass, mock_entry)
    assert _state(hass, "binary_sensor", "picked_up_today").state == "off"

    events = []
    hass.bus.async_listen("mensamax_meal_picked_up", events.append)
    mock_client.get_meal_plan.side_effect = lambda s, e: build_plan()
    coordinator = mock_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["meal"] == "Spaghetti"

    mock_client.get_account.side_effect = MensaMaxConnectionError("down")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "balance").state == "unavailable"

    mock_client.get_account.side_effect = MensaMaxAuthError("gone")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert any(hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    assert isinstance(plan[today], MealDay)


async def test_cancel_intent_and_errors(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Cancelling by voice needs a confirmation; refusals are spoken."""
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.mensamax.api import MensaMaxOrderError

    freezer.move_to("2027-01-05 09:00:00+01:00")
    await _setup(hass, mock_entry)

    response = await intent.async_handle(
        hass, "test", "MensaMaxCancel", {"day": {"value": "morgen"}}
    )
    assert "Hähnchen" in response.speech["plain"]["speech"]
    response = await intent.async_handle(hass, "test", "MensaMaxConfirm", {})
    assert response.speech["plain"]["speech"].startswith("Storniert")
    mock_client.cancel_meal.assert_awaited_once()

    response = await intent.async_handle(
        hass, "test", "MensaMaxCancel", {"day": {"value": "übermorgen"}}
    )
    assert "nichts bestellt" in response.speech["plain"]["speech"]

    response = await intent.async_handle(
        hass,
        "test",
        "MensaMaxOrder",
        {"menu": {"value": 9}, "day": {"value": "morgen"}},
    )
    assert "kein Menü 9" in response.speech["plain"]["speech"]

    response = await intent.async_handle(
        hass, "test", "MensaMaxGetMenu", {"day": {"value": "samstag"}}
    )
    assert "kein Essen" in response.speech["plain"]["speech"]
    response = await intent.async_handle(
        hass, "test", "MensaMaxGetMenu", {"day": {"value": "nächster mittwoch"}}
    )
    assert "nichts bestellt" in response.speech["plain"]["speech"]

    mock_client.order_meal.side_effect = MensaMaxOrderError("Konto nicht gedeckt")
    await intent.async_handle(
        hass,
        "test",
        "MensaMaxOrder",
        {"menu": {"value": 1}, "day": {"value": "nächster mittwoch"}},
    )
    response = await intent.async_handle(hass, "test", "MensaMaxConfirm", {})
    speech = response.speech["plain"]["speech"]
    assert speech.startswith("Das hat nicht geklappt")
    assert "Konto nicht gedeckt" in speech

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {
                "config_entry_id": mock_entry.entry_id,
                "date": "2027-01-13",
                "menu": 1,
            },
            blocking=True,
        )
    mock_client.order_meal.side_effect = MensaMaxConnectionError("down")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {"config_entry_id": mock_entry.entry_id, "date": "2027-01-13", "menu": 1},
            blocking=True,
        )
    mock_client.order_meal.side_effect = MensaMaxAuthError("gone")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "order_meal",
            {"config_entry_id": mock_entry.entry_id, "date": "2027-01-13", "menu": 1},
            blocking=True,
        )


async def test_meal_states_without_order(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """Days without an order or without service get a translatable state."""
    from custom_components.mensamax.sensor import _meal_state

    await _setup(hass, mock_entry)
    coordinator = mock_entry.runtime_data
    today = dt_util.now().date()
    later = today + timedelta(days=8)
    assert _meal_state(coordinator, None, later) == "nothing_ordered"
    assert _meal_state(coordinator, None, today + timedelta(days=3)) == "no_service"
    assert _meal_state(coordinator, None, None) == "nothing_ordered"


async def test_switches_and_cancel_button(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Switches order and cancel like the portal; the button cancels today."""
    freezer.move_to("2027-01-05 09:00:00+01:00")  # Tuesday
    await _setup(hass, mock_entry)
    registry = er.async_get(hass)

    def entity(platform: str, key: str) -> str:
        entity_id = registry.async_get_entity_id(
            platform, DOMAIN, f"mensahome.de_gs124_4711_{key}"
        )
        assert entity_id, key
        return entity_id

    today_1 = entity("switch", "order_1_1")
    assert hass.states.get(today_1).state == "on"
    assert hass.states.get(today_1).attributes["meal"] == "Spaghetti"
    assert hass.states.get(entity("switch", "order_1_2")).state == "off"
    assert hass.states.get(entity("switch", "order_0_1")).state == "unavailable"
    assert hass.states.get(today_1).name.endswith("Tue menu 1")
    week = entity("number", "week")
    assert hass.states.get(week).state == "0"
    assert hass.states.get(week).attributes["days"][1] == "2027-01-05"

    async def show_week(offset: int) -> None:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": week, "value": offset}, blocking=True
        )

    # Order a free day next week.
    await show_week(1)
    assert hass.states.get(week).attributes["monday"] == "2027-01-11"
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": entity("switch", "order_2_2")},
        blocking=True,
    )
    mock_client.order_meal.assert_awaited_once_with(6)
    await show_week(0)

    # Picking menu 2 tomorrow replaces menu 1.
    mock_client.order_meal.reset_mock()
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": entity("switch", "order_2_2")},
        blocking=True,
    )
    mock_client.cancel_meal.assert_awaited_once_with(3, 1)
    mock_client.order_meal.assert_awaited_once_with(4)

    # Switching off cancels.
    mock_client.cancel_meal.reset_mock()
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": entity("switch", "order_2_1")},
        blocking=True,
    )
    mock_client.cancel_meal.assert_awaited_once_with(3, 1)

    # Cancel today.
    mock_client.cancel_meal.reset_mock()
    button = entity("button", "cancel_today")
    assert hass.states.get(button).state != "unavailable"
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    mock_client.cancel_meal.assert_awaited_once_with(1, 1)


async def test_cancel_button_after_deadline(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """The cancel button is unavailable after the deadline."""
    from .conftest import build_plan

    freezer.move_to("2027-01-05 09:00:00+01:00")
    plan = build_plan()
    today = dt_util.now().date()
    plan[today].meals[0].cancel_deadline = dt_util.now() - timedelta(hours=2)
    mock_client.get_meal_plan.side_effect = lambda s, e: plan
    await _setup(hass, mock_entry)
    entity_id = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, "mensahome.de_gs124_4711_cancel_today"
    )
    assert hass.states.get(entity_id).state == "unavailable"
    deadline = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, "mensahome.de_gs124_4711_cancel_deadline_today"
    )
    assert hass.states.get(deadline).state.startswith("2027-01-05T06:00")


async def test_pickup_statistics(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """Past pick-ups give an average time and the missed meals."""
    from datetime import datetime

    from custom_components.mensamax.api import Pickup

    freezer.move_to("2027-01-20 15:00:00+01:00")
    tz = dt_util.get_default_time_zone()

    def pickups(day):
        monday = day - timedelta(days=day.weekday())
        tuesday = monday + timedelta(days=1)
        return {
            monday: Pickup(
                1,
                monday,
                datetime(monday.year, monday.month, monday.day, 12, 0, tzinfo=tz),
            ),
            tuesday: Pickup(2, tuesday, None),
        }

    mock_client.get_pickups.side_effect = pickups
    await _setup(hass, mock_entry)
    average = _state(hass, "sensor", "pickup_average")
    assert average.state == "12:00"
    assert average.attributes["count"] >= 4
    assert average.attributes["history"][0]["date"] == "2027-01-19"
    assert average.attributes["earliest"] == average.attributes["latest"] == "12:00"
    missed = _state(hass, "sensor", "not_picked_up")
    assert int(missed.state) >= 4
    assert mock_client.get_pickups.await_count == 9


async def test_dishes_and_ratings(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_entry: MockConfigEntry,
    freezer,
    hass_storage,
) -> None:
    """Own ratings are stored per dish and shown wherever it comes again."""
    freezer.move_to("2027-01-05 13:00:00+01:00")  # Tuesday
    await _setup(hass, mock_entry)
    registry = er.async_get(hass)

    def entity(platform: str, key: str) -> str:
        entity_id = registry.async_get_entity_id(
            platform, DOMAIN, f"mensahome.de_gs124_4711_{key}"
        )
        assert entity_id, key
        return entity_id

    rating = entity("select", "rating")
    state = hass.states.get(rating)
    assert state.state == "none"
    assert state.attributes["meal"] == "Spaghetti"

    await hass.services.async_call(
        "select", "select_option", {"entity_id": rating, "option": "5"}, blocking=True
    )
    assert hass.states.get(rating).state == "5"
    stored = hass_storage[f"mensamax.{mock_entry.entry_id}.ratings"]["data"]
    assert stored["ratings"]["900"]["stars"] == 5

    # The dish (id 900) is offered again next week as menu 1 on Wednesday.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity("number", "week"), "value": 1},
        blocking=True,
    )
    again = hass.states.get(entity("switch", "order_2_1"))
    assert again.attributes["rating"] == 5
    assert again.attributes["times_ordered"] >= 1

    dishes = hass.states.get(entity("sensor", "dishes"))
    assert int(dishes.state) == 5
    assert dishes.attributes["rated"][0]["name"] == "Spaghetti"

    # Tomorrow's meal is ordered but not picked up yet: no rating.
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "rate_dish",
            {"config_entry_id": mock_entry.entry_id, "date": "2027-01-06", "stars": 2},
            blocking=True,
        )
    assert err.value.translation_key == "not_picked_up"
    result = await hass.services.async_call(
        DOMAIN,
        "rate_dish",
        {"config_entry_id": mock_entry.entry_id, "date": "2027-01-05", "stars": 4},
        blocking=True,
        return_response=True,
    )
    assert result["meal"] == "Spaghetti"
    assert hass.states.get(rating).state == "4"
    await hass.services.async_call(
        DOMAIN,
        "rate_dish",
        {"config_entry_id": mock_entry.entry_id, "date": "2027-01-05", "stars": 0},
        blocking=True,
    )
    assert hass.states.get(rating).state == "none"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "rate_dish",
            {"config_entry_id": mock_entry.entry_id, "date": "2027-01-13", "stars": 3},
            blocking=True,
        )


async def test_rate_by_switch(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """The week plan rates through the menu switch."""
    freezer.move_to("2027-01-05 13:00:00+01:00")
    await _setup(hass, mock_entry)
    registry = er.async_get(hass)
    today_1 = registry.async_get_entity_id(
        "switch", DOMAIN, "mensahome.de_gs124_4711_order_1_1"
    )
    assert hass.states.get(today_1).attributes["menu_number"] == 1
    await hass.services.async_call(
        DOMAIN, "rate_dish", {"stars": 3}, target={"entity_id": today_1}, blocking=True
    )
    assert hass.states.get(today_1).attributes["rating"] == 3
    tomorrow_1 = registry.async_get_entity_id(
        "switch", DOMAIN, "mensahome.de_gs124_4711_order_2_1"
    )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "rate_dish", {"entity_id": tomorrow_1, "stars": 3}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "rate_dish", {"entity_id": "sensor.sun", "stars": 3}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "rate_dish",
            {"config_entry_id": mock_entry.entry_id, "stars": 3},
            blocking=True,
        )


async def test_cancel_not_applied(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """A cancellation the portal accepts but does not apply is reported."""
    await _setup(hass, mock_entry)
    from homeassistant.exceptions import HomeAssistantError

    mock_client.cancel_meal.side_effect = None
    tomorrow = dt_util.now().date() + timedelta(days=1)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "cancel_meal",
            {"config_entry_id": mock_entry.entry_id, "date": tomorrow.isoformat()},
            blocking=True,
        )
    assert "still ordered" in str(err.value)


async def test_tomorrow_sensor_and_button(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """Tomorrow's meal is shown and can be cancelled."""
    await _setup(hass, mock_entry)
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id(
        "sensor", DOMAIN, "mensahome.de_gs124_4711_meal_tomorrow"
    )
    button = registry.async_get_entity_id(
        "button", DOMAIN, "mensahome.de_gs124_4711_cancel_tomorrow"
    )
    assert hass.states.get(sensor).state.startswith("Hähnchen")
    assert hass.states.get(button).state != "unavailable"
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    mock_client.cancel_meal.assert_awaited_once_with(3, 1)
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "nothing_ordered"
    assert hass.states.get(button).state == "unavailable"


async def test_cancel_button_turns_unavailable_at_deadline(
    hass: HomeAssistant, mock_client: MagicMock, mock_entry: MockConfigEntry, freezer
) -> None:
    """The tomorrow button becomes unavailable when its deadline passes."""
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from .conftest import build_plan

    plan = build_plan()
    mock_client.get_meal_plan.side_effect = lambda s, e: plan
    await _setup(hass, mock_entry)
    button = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, "mensahome.de_gs124_4711_cancel_tomorrow"
    )
    assert hass.states.get(button).state != "unavailable"
    freezer.tick(timedelta(hours=21))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(button).state == "unavailable"
