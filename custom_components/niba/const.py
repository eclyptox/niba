"""Constants for the Niba integration."""

from __future__ import annotations

DOMAIN = "niba"
PLATFORMS: list[str] = ["button", "sensor"]

NIBA_CLIENT_URL = "https://clientes.niba.es"

CONF_CUPS = "cups"
CONF_TOKEN = "token"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"

API_REFRESH_MINUTES = 60
BILLS_REFRESH_HOURS = 6

# Days of daily readings kept for the last-day sensors and the card's chart.
RECENT_DAYS = 35

# Raise a repair issue this many days before the token expires.
TOKEN_EXPIRY_WARNING_DAYS = 7

# Where the bundled dashboard card is served from.
CARD_URL = "/niba_static/niba-card.js"
