"""Constants of the MensaMax integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "mensamax"

CONF_HOST: Final = "host"
CONF_PROJECT: Final = "project"
CONF_FACILITY: Final = "facility"
CONF_LOW_BALANCE: Final = "low_balance"

DEFAULT_HOST: Final = "mensahome.de"
DEFAULT_LOW_BALANCE: Final = 10.0

UPDATE_INTERVAL: Final = timedelta(minutes=30)
# Messages and bookings change rarely: poll them on every n-th update.
SLOW_UPDATE_EVERY: Final = 4

# Days of the menu plan kept in memory, counted from the Monday of this week.
PLAN_DAYS_BEFORE: Final = 7
PLAN_DAYS_AFTER: Final = 13 * 7 - 1

MESSAGES_KEPT: Final = 5
# Weeks of past orders read for the pick-up statistics.
HISTORY_WEEKS: Final = 8
VIEW_WEEKS_BACK: Final = 52
VIEW_WEEKS_AHEAD: Final = 12
STATS_DAYS: Final = 30
DISH_HISTORY_DAYS: Final = 365

EVENT_NEW_MESSAGE: Final = f"{DOMAIN}_new_message"
EVENT_MEAL_PICKED_UP: Final = f"{DOMAIN}_meal_picked_up"

ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_DATE: Final = "date"
ATTR_MENU: Final = "menu"
ATTR_START: Final = "start"
ATTR_END: Final = "end"
ATTR_MESSAGE_ID: Final = "message_id"

SERVICE_ORDER_MEAL: Final = "order_meal"
SERVICE_CANCEL_MEAL: Final = "cancel_meal"
SERVICE_GET_MENU: Final = "get_menu"
SERVICE_MARK_MESSAGE_READ: Final = "mark_message_read"
SERVICE_RATE_DISH: Final = "rate_dish"
SERVICE_GET_MESSAGES: Final = "get_messages"
ATTR_SEARCH: Final = "search"
ATTR_LIMIT: Final = "limit"
ATTR_ONLY_SPECIAL: Final = "only_special"
ATTR_STARS: Final = "stars"
