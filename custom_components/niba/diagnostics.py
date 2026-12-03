"""Diagnostics for Niba: what the private API answered, with personal data out."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import card_payload
from .const import CONF_CUPS, CONF_PASSWORD, CONF_TOKEN
from .coordinator import NibaCoordinator

TO_REDACT = {
    CONF_TOKEN,
    CONF_PASSWORD,
    CONF_CUPS,
    "cups_electricity",
    "email",
    "name",
    "last_name",
    "member_code",
    "contract_number",
    "address",
    "iban",
    "phone",
    "dni",
    "nif",
    "id",
    "unique_id",
    "title",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the raw payloads Niba sent, for troubleshooting its private API."""

    coordinator: NibaCoordinator = entry.runtime_data
    data = coordinator.data
    payloads: dict[str, Any] = {}
    if data is not None:
        payloads = {
            "user": dict(data.user.raw),
            "consumption_period": (
                dict(data.consumption_period.raw) if data.consumption_period else None
            ),
            "balance": dict(data.balance.raw) if data.balance else None,
            "bills": [dict(b.raw) for b in data.bills],
            "recent_days": [
                {k: v for k, v in d.raw.items() if k != "hour_measurements"}
                | {"hours": len(d.hours)}
                for d in data.recent_days
            ],
        }
    return {
        "entry": async_redact_data(
            {"title": entry.title, "data": dict(entry.data)}, TO_REDACT
        ),
        "last_update_success": coordinator.last_update_success,
        "token_expires_at": (
            coordinator.token_expires_at.isoformat()
            if coordinator.token_expires_at
            else None
        ),
        "derived": card_payload(data) if data is not None else None,
        "payloads": async_redact_data(payloads, TO_REDACT),
    }
