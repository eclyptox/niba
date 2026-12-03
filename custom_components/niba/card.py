"""Dashboard card: serve the bundled JS and feed it over the websocket.

The card does not read entity states: it subscribes to ``niba/subscribe`` and
gets the coordinator's snapshot (``api.card_payload``) pushed on every
refresh. That gives it the bill history and the daily readings, which would
be too heavy as state attributes (the recorder stores every change of those).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration
import voluptuous as vol

from .api import card_payload
from .const import CARD_URL, DOMAIN
from .coordinator import NibaCoordinator

CARD_FILE = Path(__file__).parent / "frontend" / "niba-card.js"
_SETUP_DONE = f"{DOMAIN}_card_setup"


async def async_setup_card(hass: HomeAssistant) -> None:
    """Register the websocket commands and the card, once per Home Assistant."""

    if hass.data.get(_SETUP_DONE):
        return
    hass.data[_SETUP_DONE] = True

    websocket_api.async_register_command(hass, ws_subscribe)

    # No frontend (tests, or a headless install): nothing to serve the JS to.
    if hass.http is None or "frontend" not in hass.config.components:
        return

    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    integration = await async_get_integration(hass, DOMAIN)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    # The version busts the browser cache when HACS installs an update.
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")


def _loaded_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]


def _entity_ids(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    """Map each sensor key to its entity_id, so the card can open more-info."""

    prefix = f"{entry.entry_id}_"
    return {
        reg.unique_id.removeprefix(prefix): reg.entity_id
        for reg in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if reg.unique_id.startswith(prefix)
    }


def snapshot(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return what the card draws for one config entry."""

    coordinator: NibaCoordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "cups": coordinator.cups,
        "available": coordinator.last_update_success and data is not None,
        "last_update": (
            coordinator.last_refreshed.isoformat()
            if coordinator.last_refreshed
            else None
        ),
        "entities": _entity_ids(hass, entry),
        # The token renews itself: the card has nothing to warn about.
        "auto_login": coordinator.logs_in_by_itself,
        "entries": [
            {"entry_id": e.entry_id, "title": e.title} for e in _loaded_entries(hass)
        ],
        **(card_payload(data) if data is not None else {}),
    }


@websocket_api.websocket_command(
    {
        vol.Required("type"): "niba/subscribe",
        vol.Optional("entry_id"): str,
    }
)
@callback
def ws_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Push the card's snapshot now and after every coordinator refresh."""

    entries = _loaded_entries(hass)
    wanted = msg.get("entry_id")
    entry = next(
        (e for e in entries if not wanted or e.entry_id == wanted),
        None,
    )
    if entry is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "No hay ninguna integración de Niba cargada"
            + (f" con entry_id {wanted}" if wanted else ""),
        )
        return

    @callback
    def push() -> None:
        connection.send_message(
            websocket_api.event_message(msg["id"], snapshot(hass, entry))
        )

    coordinator: NibaCoordinator = entry.runtime_data
    connection.subscriptions[msg["id"]] = coordinator.async_add_listener(push)
    connection.send_result(msg["id"])
    push()
