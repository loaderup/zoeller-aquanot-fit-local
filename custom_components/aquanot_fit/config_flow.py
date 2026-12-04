"""Set up or change the controller's local address from Home Assistant."""

from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import (
    AquaNotClient,
    CannotConnect,
    InvalidHost,
    InvalidResponse,
    normalize_host,
)
from .const import DOMAIN, MODEL

_HOST_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})


class AquaNotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure an AquaNot Fit 508 using its Local Area Network address."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair a controller after confirming that its telemetry is readable."""
        return await self._async_configure("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow the connected controller's address to be updated."""
        return await self._async_configure("reconfigure", user_input)

    async def _async_configure(
        self, step: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry() if step == "reconfigure" else None
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                host = normalize_host(user_input[CONF_HOST])
                client = AquaNotClient(async_get_clientsession(self.hass), host)
                reading = await client.read()
            except InvalidHost:
                errors[CONF_HOST] = "invalid_host"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidResponse:
                errors["base"] = "invalid_response"
            else:
                if entry is None:
                    await self.async_set_unique_id(reading.device_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=MODEL, data={CONF_HOST: host})

                if reading.device_id != entry.unique_id:
                    errors["base"] = "different_device"
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_HOST: host}
                    )

        suggested: Mapping[str, Any] | None = user_input
        if suggested is None and entry is not None:
            suggested = entry.data
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(_HOST_SCHEMA, suggested),
            errors=errors,
        )
