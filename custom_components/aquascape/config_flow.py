"""Config flow for the Aquascape integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AquascapeAPIError, AquascapeAuthError, AquascapeClient
from .const import (
    CONF_BASE_URL,
    CONF_DEVICE_TYPE,
    CONF_NAME,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    DEFAULT_BASE_URL,
    DEFAULT_SCAN_INTERVAL,
    DEVICE_TYPE_LIGHT,
    DEVICE_TYPE_PUMP,
    DOMAIN,
    PIN_POWER,
    PIN_PUMP_SPEED,
    PIN_V3,
    PUMP_SIGNATURE_PINS,
    token_unique_id,
)

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): str,
        vol.Required(CONF_TOKEN): str,
        vol.Optional(CONF_BASE_URL, default=DEFAULT_BASE_URL): str,
    }
)

REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): str})


def _is_secure_url(url: str) -> bool:
    """Require HTTPS, because the token is sent in the URL."""
    try:
        parsed = URL(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.host)


def _detect_device_type(state: dict[str, Any]) -> str | None:
    """Work out the device type from the pins it reports."""
    pins = {str(key).lower() for key in state}
    if PIN_V3.lower() in pins:
        return DEVICE_TYPE_LIGHT
    if {PIN_POWER.lower(), PIN_PUMP_SPEED.lower()} <= pins and (
        pins & PUMP_SIGNATURE_PINS
    ):
        return DEVICE_TYPE_PUMP
    return None


class AquascapeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Aquascape."""

    VERSION = 1
    MINOR_VERSION = 2

    async def _async_probe(
        self, name: str, token: str, base_url: str
    ) -> tuple[str | None, dict[str, str]]:
        """Check a token, returning the device type and any form errors."""
        client = AquascapeClient(
            async_get_clientsession(self.hass), token, base_url=base_url
        )
        try:
            connected = await client.is_connected()
            state = await client.get_all()
        except AquascapeAuthError:
            return None, {"base": "invalid_auth"}
        except AquascapeAPIError:
            return None, {"base": "cannot_connect"}
        device_type = _detect_device_type(state)
        if device_type is None:
            return None, {"base": "unsupported_device"}
        if not connected:
            # Token is valid but the device is offline. Allow the user to
            # proceed — they may want to set it up before plugging it in.
            _LOGGER.warning("Aquascape device %s reports it is offline", name)
        return device_type, {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step where the user pastes a token."""
        errors: dict[str, str] = {}

        if user_input is not None:
            name = user_input[CONF_NAME]
            token = user_input[CONF_TOKEN].strip()
            base_url = (
                user_input.get(CONF_BASE_URL, DEFAULT_BASE_URL).strip().rstrip("/")
            )
            await self.async_set_unique_id(token_unique_id(token))
            self._abort_if_unique_id_configured()

            if not _is_secure_url(base_url):
                errors["base"] = "insecure_url"
            else:
                device_type, errors = await self._async_probe(name, token, base_url)
                if not errors:
                    return self.async_create_entry(
                        title=name,
                        data={
                            CONF_NAME: name,
                            CONF_TOKEN: token,
                            CONF_BASE_URL: base_url,
                            CONF_DEVICE_TYPE: device_type,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=USER_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Start asking for a new token after the backend rejected the old one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Take a replacement token for an existing device."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            unique_id = token_unique_id(token)
            other = await self.async_set_unique_id(unique_id)
            if other is not None and other.entry_id != entry.entry_id:
                return self.async_abort(reason="already_configured")

            device_type, errors = await self._async_probe(
                entry.title, token, entry.data.get(CONF_BASE_URL, DEFAULT_BASE_URL)
            )
            if not errors and device_type != entry.data.get(
                CONF_DEVICE_TYPE, DEVICE_TYPE_LIGHT
            ):
                errors["base"] = "wrong_device_type"
            if not errors:
                changed = self.hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_TOKEN: token},
                    unique_id=unique_id,
                )
                # A loaded entry reloads itself through its update listener.
                if not changed or not entry.update_listeners:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return AquascapeOptionsFlow()


class AquascapeOptionsFlow(OptionsFlow):
    """Allow the user to tweak the poll interval after setup."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        schema = vol.Schema(
            {
                vol.Optional(CONF_SCAN_INTERVAL, default=current): vol.All(
                    int, vol.Range(min=10, max=600)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
