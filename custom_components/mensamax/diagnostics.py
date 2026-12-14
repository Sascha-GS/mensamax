"""Diagnostics of the MensaMax integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_FACILITY, CONF_PROJECT
from .coordinator import MensaMaxConfigEntry

TO_REDACT = {
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_PROJECT,
    CONF_FACILITY,
    "person_id",
    "first_name",
    "unique_id",
    "title",
    "text",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MensaMaxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics of a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(
            {"data": dict(entry.data), "options": dict(entry.options)}, TO_REDACT
        ),
        "data": async_redact_data(
            {
                "account": asdict(data.account),
                "balance": asdict(data.balance),
                "days": {
                    day.isoformat(): {
                        "message": meal_day.message,
                        "self_order_allowed": meal_day.self_order_allowed,
                        "self_cancel_allowed": meal_day.self_cancel_allowed,
                        "meals": [meal.as_dict() for meal in meal_day.meals],
                    }
                    for day, meal_day in data.days.items()
                },
                "pickups": {
                    day.isoformat(): asdict(pickup)
                    for day, pickup in data.pickups.items()
                },
                "message_count": len(data.messages),
                "booking_count": len(data.bookings),
            },
            TO_REDACT,
        ),
    }
