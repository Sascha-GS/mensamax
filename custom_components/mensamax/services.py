"""Actions of the MensaMax integration."""

from __future__ import annotations

from datetime import date, timedelta

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
import voluptuous as vol

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_DATE,
    ATTR_END,
    ATTR_LIMIT,
    ATTR_MENU,
    ATTR_MESSAGE_ID,
    ATTR_ONLY_SPECIAL,
    ATTR_SEARCH,
    ATTR_STARS,
    ATTR_START,
    DOMAIN,
    SERVICE_CANCEL_MEAL,
    SERVICE_GET_MENU,
    SERVICE_GET_MESSAGES,
    SERVICE_MARK_MESSAGE_READ,
    SERVICE_ORDER_MEAL,
    SERVICE_RATE_DISH,
)
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator

MAX_MENU_DAYS = 31

ORDER_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_DATE): cv.date,
        vol.Required(ATTR_MENU): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
    }
)
CANCEL_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_DATE): cv.date,
    }
)
GET_MENU_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_START): cv.date,
        vol.Optional(ATTR_END): cv.date,
    }
)
RATE_SCHEMA = vol.All(
    cv.has_at_least_one_key(ATTR_ENTITY_ID, ATTR_CONFIG_ENTRY_ID),
    vol.Schema(
        {
            vol.Optional(ATTR_ENTITY_ID): cv.entity_ids,
            vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
            vol.Optional(ATTR_DATE): cv.date,
            vol.Optional(ATTR_MENU): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
            vol.Required(ATTR_STARS): vol.All(vol.Coerce(int), vol.Range(min=0, max=5)),
        }
    ),
)
MESSAGE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_MESSAGE_ID): vol.Coerce(int),
    }
)

GET_MESSAGES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_SEARCH): cv.string,
        vol.Optional(ATTR_LIMIT, default=10): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=200)
        ),
        vol.Optional(ATTR_ONLY_SPECIAL, default=False): cv.boolean,
    }
)


def get_coordinator(hass: HomeAssistant, entry_id: str) -> MensaMaxCoordinator:
    """Return the coordinator of a loaded config entry."""
    entry: MensaMaxConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )
    return entry.runtime_data


async def _order(call: ServiceCall) -> ServiceResponse:
    coordinator = get_coordinator(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    meal = await coordinator.async_order(call.data[ATTR_DATE], call.data[ATTR_MENU])
    return meal.as_dict() if call.return_response else None


async def _cancel(call: ServiceCall) -> ServiceResponse:
    coordinator = get_coordinator(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    meal = await coordinator.async_cancel(call.data[ATTR_DATE])
    return meal.as_dict() if call.return_response else None


async def _get_menu(call: ServiceCall) -> ServiceResponse:
    coordinator = get_coordinator(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    start: date = call.data[ATTR_START]
    end: date = call.data.get(ATTR_END, start)
    if end < start:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="end_before_start"
        )
    end = min(end, start + timedelta(days=MAX_MENU_DAYS))
    days = await coordinator.async_get_days(start, end)
    return {
        "days": [
            {
                "date": day.isoformat(),
                "message": days[day].message,
                "meals": [meal.as_dict() for meal in days[day].meals],
            }
            for day in sorted(days)
        ]
    }


def _meal_switch(hass: HomeAssistant, entity_id: str) -> tuple[str, date, int]:
    """Return config entry, date and menu of a MensaMax meal switch."""
    entry = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    if (
        entry is None
        or entry.platform != DOMAIN
        or entry.config_entry_id is None
        or state is None
        or "date" not in state.attributes
        or "menu_number" not in state.attributes
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_a_meal",
            translation_placeholders={"entity_id": entity_id},
        )
    return (
        entry.config_entry_id,
        date.fromisoformat(state.attributes["date"]),
        int(state.attributes["menu_number"]),
    )


async def _rate(call: ServiceCall) -> ServiceResponse:
    if entity_ids := call.data.get(ATTR_ENTITY_ID):
        entry_id, day, menu = _meal_switch(call.hass, entity_ids[0])
    else:
        if ATTR_DATE not in call.data:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="date_missing"
            )
        entry_id = call.data[ATTR_CONFIG_ENTRY_ID]
        day, menu = call.data[ATTR_DATE], call.data.get(ATTR_MENU)
    coordinator = get_coordinator(call.hass, entry_id)
    meal = await coordinator.async_meal_for_rating(day, menu)
    await coordinator.async_rate(meal, call.data[ATTR_STARS])
    return (
        {"meal": meal.title, "dish_id": meal.dish_id, "stars": call.data[ATTR_STARS]}
        if call.return_response
        else None
    )


async def _get_messages(call: ServiceCall) -> ServiceResponse:
    coordinator = get_coordinator(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    messages = coordinator.find_messages(
        call.data.get(ATTR_SEARCH),
        call.data[ATTR_LIMIT],
        call.data[ATTR_ONLY_SPECIAL],
    )
    return {"messages": [coordinator.message_as_dict(m) for m in messages]}


async def _mark_read(call: ServiceCall) -> None:
    coordinator = get_coordinator(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    await coordinator.async_mark_message_read(call.data[ATTR_MESSAGE_ID])


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_ORDER_MEAL,
        _order,
        schema=ORDER_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CANCEL_MEAL,
        _cancel,
        schema=CANCEL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_MENU,
        _get_menu,
        schema=GET_MENU_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_MESSAGES,
        _get_messages,
        schema=GET_MESSAGES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_MARK_MESSAGE_READ, _mark_read, schema=MESSAGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RATE_DISH,
        _rate,
        schema=RATE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
