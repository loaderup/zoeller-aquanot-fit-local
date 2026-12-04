"""Home Assistant integration for the Zoeller AquaNot Fit 508."""

from pathlib import Path

from homeassistant.components import panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .activity import activity_cache_store
from .const import DOMAIN
from .coordinator import AquaNotConfigEntry, AquaNotCoordinator, display_cache_store
from .diagnostics import async_register_diagnostics

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]
_PANEL_SCRIPT = "/aquanot-fit-diagnostics.js"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the private diagnostics export and its Home Assistant panel."""
    async_register_diagnostics(hass)
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                _PANEL_SCRIPT,
                str(Path(__file__).with_name("diagnostics-panel.js")),
                cache_headers=False,
            )
        ]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="aquanot-fit-diagnostics",
        webcomponent_name="aquanot-fit-diagnostics-panel",
        sidebar_title="AquaNot Diagnostics",
        sidebar_icon="mdi:water-pump",
        module_url=_PANEL_SCRIPT,
        require_admin=True,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AquaNotConfigEntry) -> bool:
    """Start polling the device and set up its entities."""
    if entry.unique_id is None:
        raise ConfigEntryError("The setup entry is missing its device identifier")

    coordinator = AquaNotCoordinator(hass, entry, entry.unique_id)
    await coordinator.async_load_cache()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), "initial pump telemetry refresh"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AquaNotConfigEntry) -> bool:
    """Remove the device's entities when the entry is unloaded."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: AquaNotConfigEntry) -> None:
    """Remove saved readings and activity when the device entry is deleted."""
    await display_cache_store(hass, entry.entry_id).async_remove()
    await activity_cache_store(hass, entry.entry_id).async_remove()
