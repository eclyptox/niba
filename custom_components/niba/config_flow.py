"""Config flow for Niba.

Two ways in: the account's email and password (the integration then logs in
by itself and renews the token, which Niba now issues for 16 hours), or a
token pasted from the browser. Adding, reauth and reconfigure all offer both.
"""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .api import (
    NibaApiClient,
    NibaApiError,
    NibaAuthError,
    decode_token,
    normalize_cups,
)
from .const import (
    CONF_CUPS,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_TOKEN,
    DOMAIN,
    NIBA_CLIENT_URL,
)

PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)
EMAIL_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
)


async def _discover_cups(client: NibaApiClient) -> tuple[str, ...]:
    """Return the account's CUPS, or an empty tuple if they can't be read.

    Niba's frontend takes the CUPS from the contract rather than asking for
    it. Offering those values avoids the typos and stale codes that surface
    later as ``value_error.cups_not_found``.
    """

    try:
        contracts = await client.get_contracts()
    except NibaApiError:
        return ()

    active = [c.cups for c in contracts if c.is_active_electricity and c.cups]
    other = [c.cups for c in contracts if not c.is_active_electricity and c.cups]
    seen: dict[str, None] = {}
    for cups in [*active, *other]:
        seen.setdefault(normalize_cups(cups), None)
    return tuple(seen)


def _login_schema(email: str | None = None) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_EMAIL, default=email or vol.UNDEFINED): EMAIL_SELECTOR,
            vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
        }
    )


TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): str})


class NibaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Credentials (email + password, or a token) → CUPS."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow state shared between the steps."""

        self._credentials: dict[str, str] = {}
        self._user_email: str | None = None
        self._discovered: tuple[str, ...] = ()

    # ── Adding a supply point ─────────────────────────────────────────────

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Choose how to sign in."""

        return self.async_show_menu(step_id="user", menu_options=["login", "token"])

    async def async_step_login(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Sign in with the Niba account's email and password."""

        errors: dict[str, str] = {}
        if user_input is not None:
            client, error = await self._async_try_login(user_input)
            if client is not None:
                return await self._async_signed_in(client, user_input)
            errors = error

        return self.async_show_form(
            step_id="login",
            data_schema=self.add_suggested_values_to_schema(
                _login_schema(), user_input or {}
            ),
            errors=errors,
            description_placeholders={"url": NIBA_CLIENT_URL},
        )

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Sign in with a token copied from the browser."""

        errors: dict[str, str] = {}
        if user_input is not None:
            client, errors = await self._async_try_token(user_input[CONF_TOKEN])
            if client is not None:
                return await self._async_signed_in(client, {})

        return self.async_show_form(
            step_id="token",
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders={"url": NIBA_CLIENT_URL},
        )

    async def _async_signed_in(
        self, client: NibaApiClient, credentials: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        info = client.token_info
        self._user_email = info.email
        self._credentials = {CONF_TOKEN: info.raw_token}
        if credentials:
            self._credentials[CONF_EMAIL] = credentials[CONF_EMAIL].strip()
            self._credentials[CONF_PASSWORD] = credentials[CONF_PASSWORD]
        self._discovered = await _discover_cups(client)
        return await self.async_step_cups()

    async def async_step_cups(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Pick the supply point, validated by fetching its current period."""

        errors: dict[str, str] = {}
        if user_input is not None:
            cups = normalize_cups(user_input[CONF_CUPS])
            try:
                await self._client(self._credentials).get_consumption_period(cups)
            except NibaAuthError:
                errors["base"] = "invalid_auth"
            except NibaApiError:
                errors[CONF_CUPS] = "invalid_cups"
            except Exception:  # noqa: BLE001
                errors["base"] = "unknown"
            else:
                # Include the CUPS so one Niba account can hold several
                # supply points; existing entries keep their email unique_id.
                unique_id = f"{self._user_email}:{cups}" if self._user_email else cups
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Niba {cups}",
                    data={**self._credentials, CONF_CUPS: cups},
                )

        if self._discovered:
            schema = vol.Schema(
                {
                    vol.Required(CONF_CUPS, default=self._discovered[0]): vol.In(
                        self._discovered
                    )
                }
            )
        else:
            schema = vol.Schema({vol.Required(CONF_CUPS): str})

        return self.async_show_form(step_id="cups", data_schema=schema, errors=errors)

    # ── Reauth and reconfigure ────────────────────────────────────────────

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Start the reauth flow when Niba stops accepting the entry."""

        return self.async_show_menu(
            step_id="reauth", menu_options=["reauth_login", "reauth_confirm"]
        )

    async def async_step_reauth_login(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Reauth with email and password."""

        return await self._async_new_login(
            "reauth_login", self._get_reauth_entry(), user_input
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Reauth with a new pasted token."""

        return await self._async_new_token(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change how the entry signs in, or swap the token early."""

        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["reconfigure_login", "reconfigure_token"],
        )

    async def async_step_reconfigure_login(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Reconfigure to sign in with email and password."""

        return await self._async_new_login(
            "reconfigure_login", self._get_reconfigure_entry(), user_input
        )

    async def async_step_reconfigure_token(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Reconfigure with a new pasted token."""

        return await self._async_new_token(
            "reconfigure_token", self._get_reconfigure_entry(), user_input
        )

    async def _async_new_login(
        self,
        step_id: str,
        entry: config_entries.ConfigEntry,
        user_input: dict[str, Any] | None,
    ) -> config_entries.ConfigFlowResult:
        """Switch ``entry`` to email and password, and reload it."""

        errors: dict[str, str] = {}
        if user_input is not None:
            client, errors = await self._async_try_login(user_input, entry)
            if client is not None:
                return self.async_update_reload_and_abort(
                    entry,
                    data={
                        **entry.data,
                        CONF_TOKEN: client.token_info.raw_token,
                        CONF_EMAIL: user_input[CONF_EMAIL].strip(),
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )

        email = entry.data.get(CONF_EMAIL) or _account_email(entry)
        return self.async_show_form(
            step_id=step_id,
            data_schema=_login_schema(email),
            errors=errors,
            description_placeholders={"url": NIBA_CLIENT_URL},
        )

    async def _async_new_token(
        self,
        step_id: str,
        entry: config_entries.ConfigEntry,
        user_input: dict[str, Any] | None,
    ) -> config_entries.ConfigFlowResult:
        """Validate a replacement token for ``entry`` and reload it.

        A pasted token replaces the email and password too: keeping them
        would have the client log in again and discard the token.
        """

        errors: dict[str, str] = {}
        if user_input is not None:
            client, errors = await self._async_try_token(user_input[CONF_TOKEN], entry)
            if client is not None:
                data = {
                    k: v
                    for k, v in entry.data.items()
                    if k not in (CONF_EMAIL, CONF_PASSWORD)
                }
                return self.async_update_reload_and_abort(
                    entry, data={**data, CONF_TOKEN: client.token_info.raw_token}
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders={"url": NIBA_CLIENT_URL},
        )

    # ── Validation shared by every step ───────────────────────────────────

    def _client(self, credentials: dict[str, Any]) -> NibaApiClient:
        return NibaApiClient(
            async_get_clientsession(self.hass),
            credentials.get(CONF_TOKEN),
            email=credentials.get(CONF_EMAIL),
            password=credentials.get(CONF_PASSWORD),
        )

    async def _async_try_login(
        self,
        user_input: dict[str, Any],
        entry: config_entries.ConfigEntry | None = None,
    ) -> tuple[NibaApiClient | None, dict[str, str]]:
        """Log in; return the client, or the errors to show."""

        try:
            client = self._client(
                {
                    CONF_EMAIL: user_input[CONF_EMAIL],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
            )
            await client.login()
            if entry is not None and not _same_account(entry, client.token_info.email):
                return None, {"base": "wrong_account"}
            await client.validate_token()
        except NibaAuthError:
            return None, {"base": "invalid_login"}
        except NibaApiError:
            return None, {"base": "cannot_connect"}
        except Exception:  # noqa: BLE001
            return None, {"base": "unknown"}
        return client, {}

    async def _async_try_token(
        self, raw: str, entry: config_entries.ConfigEntry | None = None
    ) -> tuple[NibaApiClient | None, dict[str, str]]:
        """Check a pasted token; return the client, or the errors to show."""

        try:
            info = decode_token(raw)
            if info.is_expired:
                return None, {CONF_TOKEN: "token_expired"}
            if entry is not None and not _same_account(entry, info.email):
                return None, {CONF_TOKEN: "wrong_account"}
            client = self._client({CONF_TOKEN: raw})
            await client.validate_token()
        except NibaAuthError:
            return None, {CONF_TOKEN: "invalid_auth"}
        except NibaApiError:
            return None, {"base": "cannot_connect"}
        except Exception:  # noqa: BLE001
            return None, {"base": "unknown"}
        return client, {}


def _account_email(entry: config_entries.ConfigEntry) -> str | None:
    """Return the account email the entry was set up with, if it has one."""

    unique_id = entry.unique_id or ""
    return unique_id.split(":", 1)[0] if "@" in unique_id else None


def _same_account(entry: config_entries.ConfigEntry, email: str | None) -> bool:
    """Return whether a token belongs to the account the entry was set up with.

    The unique_id starts with the account email (``email:cups``). A token of
    another Niba account would silently swap whose data the entry shows.
    Entries or tokens without an email cannot be checked and are let through.
    """

    expected = _account_email(entry)
    if not email or not expected:
        return True
    return expected.lower() == email.lower()
