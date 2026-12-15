"""Config flow of the MensaMax integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from . import create_client
from .api import Account, MensaMaxAuthError, MensaMaxError
from .const import (
    CONF_FACILITY,
    CONF_HOST,
    CONF_LOW_BALANCE,
    CONF_PROJECT,
    DEFAULT_HOST,
    DEFAULT_LOW_BALANCE,
    DOMAIN,
)
from .coordinator import MensaMaxConfigEntry

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=DEFAULT_HOST): TextSelector(),
        vol.Required(CONF_PROJECT): TextSelector(),
        vol.Required(CONF_FACILITY): TextSelector(),
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)

REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


def _unique_id(host: str, project: str, person_id: str) -> str:
    return f"{host.strip().lower()}_{project.strip().lower()}_{person_id}"


class MensaMaxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MensaMax."""

    VERSION = 1

    _last_error: str = ""

    async def _async_validate(
        self, data: dict[str, Any]
    ) -> tuple[Account | None, dict[str, str]]:
        """Log in with data; return the account or form errors."""
        client = create_client(self.hass, data)
        self._last_error = ""
        try:
            await client.login()
            account, _ = await client.get_account()
        except MensaMaxAuthError as err:
            self._last_error = str(err)
            return None, {"base": "invalid_auth"}
        except MensaMaxError as err:
            self._last_error = str(err)
            _LOGGER.warning("Cannot connect to MensaMax: %s", err)
            return None, {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while connecting to MensaMax")
            return None, {"base": "unknown"}
        finally:
            await client.close()
        return account, {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the portal and the credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = (
                user_input[CONF_HOST]
                .strip()
                .removeprefix("https://")
                .removeprefix("http://")
                .split("/")[0]
            )
            account, errors = await self._async_validate(user_input)
            if account:
                await self.async_set_unique_id(
                    _unique_id(
                        user_input[CONF_HOST],
                        user_input[CONF_PROJECT],
                        account.person_id,
                    )
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=account.first_name or user_input[CONF_USERNAME],
                    data=user_input,
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
            description_placeholders={"error": self._last_error or "-"},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            account, errors = await self._async_validate(data)
            if account:
                await self.async_set_unique_id(
                    _unique_id(data[CONF_HOST], data[CONF_PROJECT], account.person_id)
                )
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={
                "username": entry.data[CONF_USERNAME],
                "error": self._last_error or "-",
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: MensaMaxConfigEntry) -> MensaMaxOptionsFlow:
        """Return the options flow."""
        return MensaMaxOptionsFlow()


class MensaMaxOptionsFlow(OptionsFlowWithReload):
    """Options of MensaMax."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the low balance threshold."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_LOW_BALANCE): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        max=500,
                        step=0.5,
                        unit_of_measurement="€",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema,
                {
                    CONF_LOW_BALANCE: self.config_entry.options.get(
                        CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE
                    )
                },
            ),
        )
