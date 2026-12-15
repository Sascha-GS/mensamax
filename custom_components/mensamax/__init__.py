"""The MensaMax integration."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import MensaMaxAuthError, MensaMaxClient, MensaMaxError
from .const import CONF_FACILITY, CONF_HOST, CONF_PROJECT, DOMAIN
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .intents import async_setup_intents
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the actions and intents of the integration."""
    async_setup_services(hass)
    async_setup_intents(hass)
    return True


def create_client(hass: HomeAssistant, data: dict) -> MensaMaxClient:
    """Create a client with its own session and cookie jar."""
    return MensaMaxClient(
        async_create_clientsession(hass),
        data[CONF_HOST],
        data[CONF_PROJECT],
        data[CONF_FACILITY],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
    )


async def async_setup_entry(hass: HomeAssistant, entry: MensaMaxConfigEntry) -> bool:
    """Set up MensaMax from a config entry."""
    client = create_client(hass, dict(entry.data))
    try:
        await client.login()
    except MensaMaxAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except MensaMaxError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"error": str(err)},
        ) from err

    coordinator = MensaMaxCoordinator(hass, entry, client)
    await coordinator.async_load_ratings()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MensaMaxConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
