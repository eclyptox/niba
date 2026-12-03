"""Home Assistant integration for Niba."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .const import CONF_EMAIL, CONF_PASSWORD, CONF_TOKEN, PLATFORMS

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Niba from a config entry."""

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .api import NibaApiClient
    from .card import async_setup_card
    from .coordinator import NibaCoordinator

    await async_setup_card(hass)

    session = async_get_clientsession(hass)
    client = NibaApiClient(
        session,
        entry.data.get(CONF_TOKEN),
        email=entry.data.get(CONF_EMAIL),
        password=entry.data.get(CONF_PASSWORD),
    )
    coordinator = NibaCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the entry's token-expiry repair issue along with it."""

    from homeassistant.helpers import issue_registry as ir

    from .const import DOMAIN

    ir.async_delete_issue(hass, DOMAIN, f"token_expiring_{entry.entry_id}")
