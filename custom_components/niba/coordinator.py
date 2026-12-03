"""Data coordinator for Niba."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import logging

from homeassistant.components.persistent_notification import async_create as pn_create
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    DailyConsumption,
    NibaApiClient,
    NibaApiError,
    NibaAuthError,
    NibaData,
    decode_token,
    normalize_cups,
)
from .const import (
    API_REFRESH_MINUTES,
    BILLS_REFRESH_HOURS,
    CONF_CUPS,
    CONF_TOKEN,
    DOMAIN,
    RECENT_DAYS,
    TOKEN_EXPIRY_WARNING_DAYS,
)
from .statistics import METER_TZ, async_import_statistics

_LOGGER = logging.getLogger(__name__)


def _token_expiry(token: str | None) -> datetime | None:
    """Return the JWT expiry, or None if it cannot be decoded."""

    if not token:
        return None
    try:
        return decode_token(token).expires_at
    except NibaAuthError:
        return None


def _remaining_text(remaining: timedelta) -> str:
    """Return "3 días" / "1 día" / "16 horas", for the repair issue text."""

    if remaining.days >= 1:
        return f"{remaining.days} día" + ("s" if remaining.days > 1 else "")
    hours = max(int(remaining.total_seconds() // 3600), 1)
    return f"{hours} hora" + ("s" if hours > 1 else "")


EVENT_NEW_BILL = f"{DOMAIN}_new_bill"

# Niba's error code when the CUPS it receives is not one of the account's.
CUPS_NOT_FOUND = "cups_not_found"


class NibaCoordinator(DataUpdateCoordinator[NibaData]):
    """Fetch Niba data every hour; refresh bills only every 6 hours."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: NibaApiClient,
    ) -> None:
        """Set up the coordinator for a single configured CUPS."""

        self.client = client
        self._cups: str = normalize_cups(entry.data[CONF_CUPS])
        self._cached_bills: tuple = ()
        self._last_bills_fetch: datetime | None = None
        self._known_bill_id: str | None = None
        self._accumulated_floor: float | None = None
        self._token_expires_at = _token_expiry(entry.data.get(CONF_TOKEN))
        # With credentials the client logs in by itself; store each new token
        # so a restart does not have to log in again.
        client.on_token = self._handle_new_token
        self._entry = entry
        self._cups_rediscovered = False
        self._recent_days: tuple[DailyConsumption, ...] = ()
        self.last_refreshed: datetime | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=API_REFRESH_MINUTES),
        )

    def seed_accumulated_floor(self, value: float | None) -> None:
        """Restore the accumulated-kWh floor from a previously stored state.

        Called by the accumulated-consumption sensor when Home Assistant
        restarts, so the clamp survives a restart that lands in the gap between
        a closed billing period and its bill.
        """

        if value is None:
            return
        if self._accumulated_floor is None or value > self._accumulated_floor:
            self._accumulated_floor = value
        # The first refresh ran before the entities existed, without the
        # floor. Clamp that data now: the sensor writes its first state right
        # after restoring, and a dip there reads as a meter reset.
        if self.data is not None:
            self.data = self._finalize(self.data)

    @property
    def cups(self) -> str:
        """Return the CUPS currently used to query Niba."""

        return self._cups

    @property
    def token_expires_at(self) -> datetime | None:
        """Return when the configured token stops working, if known."""

        return self._token_expires_at

    async def async_refresh_everything(self) -> None:
        """Refresh now, bills and daily readings included."""

        self._last_bills_fetch = None
        await self.async_refresh()

    def _finalize(self, data: NibaData) -> NibaData:
        """Attach coordinator-held state and clamp the accumulated total."""

        data = replace(
            data,
            accumulated_floor=self._accumulated_floor,
            token_expires_at=self._token_expires_at,
            recent_days=self._recent_days,
        )
        self._accumulated_floor = data.accumulated_consumption
        return data

    async def _rediscover_cups(self) -> bool:
        """Replace a stale CUPS with the one Niba has on the contract.

        Niba's frontend reads the CUPS from ``/contracts`` instead of asking
        for it, so a mistyped or outdated value only shows up as a 404
        ``cups_not_found``. Asking the contract recovers without user action.
        """

        if self._cups_rediscovered:
            return False
        self._cups_rediscovered = True

        discovered = await self.client.discover_cups()
        if not discovered or discovered == self._cups:
            return False

        _LOGGER.warning(
            "Niba did not recognise the configured CUPS; using %s from the "
            "contract instead",
            discovered,
        )
        self._cups = discovered
        self.hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_CUPS: discovered}
        )
        return True

    def _handle_new_token(self, token: str) -> None:
        """Keep the token the client just got, in memory and in the entry."""

        self._token_expires_at = _token_expiry(token)
        if self._entry.data.get(CONF_TOKEN) != token:
            self.hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_TOKEN: token}
            )

    @property
    def logs_in_by_itself(self) -> bool:
        """Return whether the client renews the token with email and password."""

        return bool(getattr(self.client, "has_credentials", False))

    def _check_token_expiry(self) -> None:
        """Fail fast on an expired pasted token and warn before it expires.

        The expiry is read from the JWT itself, so there is no point asking
        Niba with a token past it: go straight to reauth. A week before, a
        repair issue gives the user time to renew it on their own schedule.
        With email and password none of this applies: the client logs in
        again by itself before the token runs out.
        """

        expires_at = self._token_expires_at
        issue_id = f"token_expiring_{self._entry.entry_id}"
        if expires_at is None or self.logs_in_by_itself:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        remaining = expires_at - datetime.now(UTC)
        if remaining <= timedelta(0):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            raise ConfigEntryAuthFailed("El token de Niba ha caducado")

        if remaining > timedelta(days=TOKEN_EXPIRY_WARNING_DAYS):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return

        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="token_expiring",
            translation_placeholders={
                "title": self._entry.title,
                "remaining": _remaining_text(remaining),
                "date": expires_at.astimezone(METER_TZ).strftime("%d/%m/%Y %H:%M"),
            },
        )

    async def _async_update_data(self) -> NibaData:
        self._check_token_expiry()
        try:
            data = await self._fetch_with_cups_recovery()
        except NibaAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except NibaApiError as err:
            raise UpdateFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(f"Error inesperado actualizando Niba: {err}") from err
        self.last_refreshed = datetime.now(UTC)
        return data

    async def _fetch_with_cups_recovery(self) -> NibaData:
        """Fetch a cycle, retrying once with the CUPS Niba has on record."""

        try:
            return await self._fetch()
        except NibaAuthError:
            raise
        except NibaApiError as err:
            if CUPS_NOT_FOUND not in str(err):
                raise
            try:
                recovered = await self._rediscover_cups()
            except NibaApiError:
                recovered = False
            if not recovered:
                raise
            return await self._fetch()

    async def _fetch(self) -> NibaData:
        """Fetch one cycle, letting Niba errors through untranslated."""

        if self._should_refresh_bills():
            data = await self.client.fetch_data(self._cups)
            self._cached_bills = data.bills
            self._last_bills_fetch = datetime.now(UTC)
            self._check_new_bill(data)
            # Hourly readings only change once a day; ride the bills cadence.
            await self._refresh_recent_days()
            # Tied to the entry so unloading cancels it instead of leaving it
            # writing to a recorder that is going away.
            self._entry.async_create_background_task(
                self.hass, self._import_statistics(), name="niba statistics import"
            )
            return self._finalize(data)

        user, consumption_period, balance = await asyncio.gather(
            self.client.get_user(),
            self.client.get_consumption_period(self._cups),
            self.client.get_balance(),
        )
        return self._finalize(
            NibaData(
                user=user,
                bills=self._cached_bills,
                consumption_period=consumption_period,
                balance=balance,
            )
        )

    async def _refresh_recent_days(self) -> None:
        """Fetch the last weeks of daily readings, keeping the old ones on error.

        They feed the last-day sensors and the card's chart. Neither is worth
        failing the whole refresh over, so a Niba error only leaves the
        previous days in place.
        """

        today = datetime.now(METER_TZ).date()
        try:
            self._recent_days = await self.client.get_consumption_daily(
                self._cups, today - timedelta(days=RECENT_DAYS), today
            )
        except NibaAuthError:
            raise
        except NibaApiError as err:
            _LOGGER.debug("Could not fetch recent daily readings: %s", err)

    async def _import_statistics(self) -> None:
        """Feed Niba's hourly readings to the Energy Dashboard."""

        try:
            await async_import_statistics(
                self.hass, self.client, self._cups, prefetched=self._recent_days
            )
        except Exception:
            _LOGGER.exception("Could not import Niba statistics")

    def _check_new_bill(self, data: NibaData) -> None:
        bill = data.last_bill
        if bill is None:
            return

        bill_id = bill.billing_code or bill.id
        if self._known_bill_id is None:
            # First load — just record, don't notify
            self._known_bill_id = bill_id
            return

        if bill_id != self._known_bill_id:
            self._known_bill_id = bill_id
            amount = (
                f"{bill.total_amount:.2f} €" if bill.total_amount is not None else "—"
            )
            msg = f"Nueva factura de Niba: **{bill.period}** — {amount}"
            pn_create(
                self.hass,
                msg,
                title="Niba — Nueva factura",
                notification_id=f"{DOMAIN}_new_bill_{bill_id}",
            )
            self.hass.bus.async_fire(
                EVENT_NEW_BILL,
                {
                    "billing_code": bill.billing_code,
                    "period": bill.period,
                    "total_amount": bill.total_amount,
                    "status": bill.status,
                },
            )
            _LOGGER.info(
                "Nueva factura Niba detectada: %s (%s)", bill.billing_code, bill.period
            )

    def _should_refresh_bills(self) -> bool:
        if self._last_bills_fetch is None:
            return True
        return datetime.now(UTC) - self._last_bills_fetch >= timedelta(
            hours=BILLS_REFRESH_HOURS
        )
