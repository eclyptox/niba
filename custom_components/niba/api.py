"""API client and parsers for Niba.

The Niba private API uses an authorization header in the form
``authorization: token <JWT>``. The JWT is copied by the user from the browser
and is decoded locally only to read non-sensitive metadata such as ``exp`` and
``email``; its signature is validated by Niba when calling ``/users/me``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import json
import logging
from typing import Any, Protocol

API_BASE_URL = "https://api.clientes.niba.es/api"

# With credentials, log in again when the token has less than this left.
# Niba's tokens lasted 90 days until late 2026; they now last 16 hours.
TOKEN_RENEW_MARGIN = timedelta(hours=1)

_LOGGER = logging.getLogger(__name__)


class NibaApiError(Exception):
    """Base exception for Niba API failures."""


class NibaAuthError(NibaApiError):
    """Raised when the Niba token is missing, invalid, or rejected."""


class NibaPayloadError(NibaApiError):
    """Raised when Niba returns data in an unexpected shape."""


class HttpResponse(Protocol):
    """Small protocol matching aiohttp-like responses used by the client."""

    status: int

    async def json(self) -> Any:
        """Return decoded JSON."""

    async def text(self) -> str:
        """Return response text."""

    def raise_for_status(self) -> None:
        """Raise an HTTP exception."""


class HttpSession(Protocol):
    """Small protocol matching aiohttp.ClientSession enough for tests."""

    def get(self, url: str, **kwargs: Any) -> Any:
        """Return an async context manager yielding an HTTP response."""

    def post(self, url: str, **kwargs: Any) -> Any:
        """Return an async context manager yielding an HTTP response."""


@dataclass(frozen=True)
class TokenInfo:
    """Decoded metadata from the JWT payload."""

    raw_token: str
    expires_at: datetime | None
    email: str | None
    payload: Mapping[str, Any]

    @property
    def is_expired(self) -> bool:
        """Return whether the token is already expired."""

        return self.expires_at is not None and self.expires_at <= datetime.now(UTC)


@dataclass(frozen=True)
class User:
    """Niba account user."""

    name: str | None
    last_name: str | None
    email: str | None
    auth_provider: str | None
    member_code: str | None
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Bill:
    """Niba bill."""

    id: str | None
    billing_code: str | None
    start_at: str | None
    end_at: str | None
    act_total_consumption: float | None
    base_amount: float | None
    tax_amount: float | None
    total_amount: float | None
    status: str | None
    self_consumption_surplus: float | None
    self_consumption_discount: float | None
    total_surplus: float | None
    wallet_surplus: float | None
    term_power: float | None
    nm_term_ener: float | None
    nm_rental_amount: float | None
    raw: Mapping[str, Any]

    @property
    def period(self) -> str | None:
        """Return a human-readable billing period."""

        if not self.start_at and not self.end_at:
            return None
        if not self.start_at:
            return self.end_at
        if not self.end_at:
            return self.start_at
        return f"{self.start_at} - {self.end_at}"


@dataclass(frozen=True)
class ConsumptionPeriod:
    """Current billing period consumption."""

    cups_electricity: str | None
    start_at: str | None
    end_at: str | None
    date_last_data: str | None
    consumption_value: float | None
    consumption_amount: float | None
    average_value: float | None
    average_amount: float | None
    estimated_consumption_amount: float | None
    estimated_consumption_value: float | None
    previous_period_comparison: float | None
    raw: Mapping[str, Any]

    @property
    def elapsed_days(self) -> int | None:
        """Return days billed so far, matching Niba's own daily averages."""

        start = _date_or_none(self.start_at)
        if start is None:
            return None
        last = _date_or_none(self.date_last_data) or _date_or_none(self.end_at)
        if last is None:
            last = datetime.now(UTC).date()
        days = (last - start).days
        return days if days > 0 else None

    @property
    def daily_average_value(self) -> float | None:
        """Return the daily kWh average, computed if Niba does not send it."""

        if self.average_value is not None:
            return self.average_value
        return self._per_day(self.consumption_value)

    @property
    def daily_average_amount(self) -> float | None:
        """Return the daily cost average, computed if Niba does not send it."""

        if self.average_amount is not None:
            return self.average_amount
        return self._per_day(self.consumption_amount)

    def _per_day(self, total: float | None) -> float | None:
        days = self.elapsed_days
        if total is None or days is None:
            return None
        return total / days


@dataclass(frozen=True)
class HourMeasurement:
    """One hourly meter reading inside a day."""

    hour: str | None
    active_value: float | None
    """kWh taken from the grid."""
    out_active_value: float | None
    """kWh exported to the grid (self-consumption surplus)."""
    reactive_value: float | None


@dataclass(frozen=True)
class DailyConsumption:
    """One day of consumption, with its hourly breakdown."""

    date: str | None
    total_active_value: float | None
    total_out_active_value: float | None
    total_reactive_value: float | None
    daily_consumption_amount: float | None
    hours: tuple[HourMeasurement, ...]
    raw: Mapping[str, Any]

    @property
    def has_data(self) -> bool:
        """Return whether Niba has published readings for this day yet."""

        return bool(self.hours) or self.total_active_value is not None

    @property
    def active_kwh(self) -> float | None:
        """Return kWh taken from the grid, summing the hours if no total."""

        if self.total_active_value is not None:
            return self.total_active_value
        values = [h.active_value for h in self.hours if h.active_value is not None]
        return sum(values) if values else None

    @property
    def export_kwh(self) -> float | None:
        """Return kWh exported to the grid, summing the hours if no total."""

        if self.total_out_active_value is not None:
            return self.total_out_active_value
        values = [
            h.out_active_value for h in self.hours if h.out_active_value is not None
        ]
        return sum(values) if values else None


@dataclass(frozen=True)
class MonthlyConsumption:
    """One month of consumption."""

    date: str | None
    consumption_value: float | None
    estimated_consumption_value: float | None
    consumption_day_avg: float | None
    self_consumption_energy: float | None
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Contract:
    """A Niba supply contract, as returned by ``/contracts``."""

    cups: str | None
    status: str | None
    contract_number: str | None
    family: str | None
    town: str | None
    raw: Mapping[str, Any]

    @property
    def is_active_electricity(self) -> bool:
        """Return whether this is a live electricity supply."""

        return (self.status or "").lower() == "active" and (
            self.family or ""
        ).lower().startswith("electric")


@dataclass(frozen=True)
class Balance:
    """Niba wallet and solar battery balances."""

    amount: float | None
    pending_amount: float | None
    total_loaded: float | None
    total_spent: float | None
    solar_battery: float | None
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class NibaData:
    """Aggregated Niba data used by the coordinator."""

    user: User
    bills: tuple[Bill, ...]
    consumption_period: ConsumptionPeriod | None
    balance: Balance | None
    accumulated_floor: float | None = None
    """Lowest value ``accumulated_consumption`` may report (see the property)."""
    token_expires_at: datetime | None = None
    """Expiry of the configured JWT, filled in by the coordinator."""
    recent_days: tuple[DailyConsumption, ...] = ()
    """Last weeks of daily readings, oldest first, refreshed with the bills."""

    @property
    def sorted_bills(self) -> tuple[Bill, ...]:
        """Return the bills newest first, undated ones last."""

        dated = sorted(
            (b for b in self.bills if b.end_at),
            key=lambda b: b.end_at or "",
            reverse=True,
        )
        return (*dated, *(b for b in self.bills if not b.end_at))

    @property
    def last_day(self) -> DailyConsumption | None:
        """Return the most recent day Niba has readings for."""

        with_data = [d for d in self.recent_days if d.date and d.has_data]
        return max(with_data, key=lambda d: d.date or "") if with_data else None

    @property
    def has_self_consumption(self) -> bool:
        """Return whether the supply exports energy (has solar self-consumption)."""

        if any((d.export_kwh or 0) > 0 for d in self.recent_days):
            return True
        if any(
            (b.self_consumption_surplus or 0) or (b.total_surplus or 0)
            for b in self.bills
        ):
            return True
        return bool(self.balance and (self.balance.solar_battery or 0) > 0)

    def bills_since(self, since: date) -> tuple[Bill, ...]:
        """Return the bills for periods ending on or after ``since``."""

        return tuple(
            b
            for b in self.bills
            if (end := _date_or_none(b.end_at)) is not None and end >= since
        )

    def bills_amount_since(self, since: date) -> float | None:
        """Return the total billed for periods ending on or after ``since``."""

        amounts = [
            b.total_amount
            for b in self.bills_since(since)
            if b.total_amount is not None
        ]
        return sum(amounts) if amounts else None

    @property
    def last_bill(self) -> Bill | None:
        """Return the most recent bill by end_at date."""

        dated = [b for b in self.bills if b.end_at is not None]
        return (
            max(dated, key=lambda b: b.end_at)
            if dated
            else (self.bills[0] if self.bills else None)
        )  # type: ignore[arg-type]

    @property
    def raw_accumulated_consumption(self) -> float | None:
        """Return historical bills plus current-period kWh, as reported by Niba."""

        values = [
            bill.act_total_consumption
            for bill in self.bills
            if bill.act_total_consumption is not None
        ]
        if (
            self.consumption_period is not None
            and self.consumption_period.consumption_value is not None
        ):
            values.append(self.consumption_period.consumption_value)
        return sum(values) if values else None

    @property
    def accumulated_consumption(self) -> float | None:
        """Return a monotonic accumulated kWh total for the Energy Dashboard.

        The raw sum dips when Niba closes a billing period: the current period
        restarts near zero days before the matching bill shows up in ``/bills``.
        Home Assistant reads a decrease on a ``TOTAL_INCREASING`` sensor as a
        meter reset, so the coordinator feeds back the highest value already
        reported as ``accumulated_floor`` and the dip is clamped away.
        """

        raw = self.raw_accumulated_consumption
        if self.accumulated_floor is None:
            return raw
        if raw is None:
            return self.accumulated_floor
        return max(raw, self.accumulated_floor)


def decode_token(token: str) -> TokenInfo:
    """Decode JWT payload metadata without verifying the signature."""

    raw_token = normalize_token(token)
    parts = raw_token.split(".")
    if len(parts) < 2:
        raise NibaAuthError("Invalid JWT format")

    try:
        payload_bytes = _base64url_decode(parts[1])
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as err:
        raise NibaAuthError("Invalid JWT payload") from err

    if not isinstance(payload, Mapping):
        raise NibaAuthError("Invalid JWT payload shape")

    exp = payload.get("exp")
    expires_at = None
    if isinstance(exp, int | float):
        expires_at = datetime.fromtimestamp(exp, UTC)

    email = payload.get("email")
    return TokenInfo(
        raw_token=raw_token,
        expires_at=expires_at,
        email=email if isinstance(email, str) else None,
        payload=payload,
    )


def normalize_token(token: str) -> str:
    """Strip optional copied authorization prefix from the JWT."""

    token = token.strip()
    prefix = "token "
    if token.lower().startswith(prefix):
        token = token[len(prefix) :].strip()
    if not token:
        raise NibaAuthError("Empty token")
    return token


def normalize_cups(cups: str) -> str:
    """Normalize CUPS before sending it to Niba endpoints.

    Niba's current frontend validates and matches electricity CUPS using the
    first 20 characters. Users often copy the full Spanish CUPS including the
    optional suffix/control characters, and Niba's private API can now return
    ``value_error.cups_not_found`` for that longer value even when the contract
    is valid.
    """

    cups = "".join(str(cups).split()).upper()
    return cups[:20] if len(cups) > 20 else cups


def parse_user(payload: Mapping[str, Any]) -> User:
    """Parse ``/users/me``."""

    return User(
        name=_str_or_none(payload.get("name")),
        last_name=_str_or_none(payload.get("last_name")),
        email=_str_or_none(payload.get("email")),
        auth_provider=_str_or_none(payload.get("auth_provider")),
        member_code=_str_or_none(payload.get("member_code")),
        raw=payload,
    )


def parse_bills(payload: Any) -> tuple[Bill, ...]:
    """Parse ``/cups/{cups}/bills``."""

    if not isinstance(payload, Sequence) or isinstance(payload, str | bytes):
        raise NibaPayloadError("Bills response must be a list")

    bills: list[Bill] = []
    for item in payload:
        if not isinstance(item, Mapping):
            raise NibaPayloadError("Bill item must be an object")
        bills.append(
            Bill(
                id=_str_or_none(item.get("id")),
                billing_code=_str_or_none(item.get("billing_code")),
                start_at=_str_or_none(item.get("start_at")),
                end_at=_str_or_none(item.get("end_at")),
                act_total_consumption=_float_or_none(item.get("act_total_consumption")),
                base_amount=_float_or_none(item.get("base_amount")),
                tax_amount=_float_or_none(item.get("tax_amount")),
                total_amount=_float_or_none(item.get("total_amount")),
                status=_str_or_none(item.get("status")),
                self_consumption_surplus=_float_or_none(
                    item.get("self_consumption_surplus")
                ),
                self_consumption_discount=_float_or_none(
                    item.get("self_consumption_discount")
                ),
                total_surplus=_float_or_none(item.get("total_surplus")),
                wallet_surplus=_float_or_none(item.get("wallet_surplus")),
                term_power=_float_or_none(item.get("term_power")),
                nm_term_ener=_float_or_none(item.get("nm_term_ener")),
                nm_rental_amount=_float_or_none(item.get("nm_rental_amount")),
                raw=item,
            )
        )
    return tuple(bills)


def parse_consumption_period(payload: Mapping[str, Any]) -> ConsumptionPeriod:
    """Parse ``/cups/{cups}/consumption-period``."""

    return ConsumptionPeriod(
        cups_electricity=_str_or_none(payload.get("cups_electricity")),
        start_at=_str_or_none(payload.get("start_at")),
        end_at=_str_or_none(payload.get("end_at")),
        date_last_data=_str_or_none(payload.get("date_last_data")),
        consumption_value=_float_or_none(payload.get("consumption_value")),
        consumption_amount=_float_or_none(payload.get("consumption_amount")),
        average_value=_float_or_none(payload.get("average_value")),
        average_amount=_float_or_none(payload.get("average_amount")),
        estimated_consumption_amount=_float_or_none(
            payload.get("estimated_consumption_amount")
        ),
        estimated_consumption_value=_float_or_none(
            payload.get("estimated_consumption_value")
        ),
        previous_period_comparison=_float_or_none(
            payload.get("previous_period_comparison")
        ),
        raw=payload,
    )


def parse_consumption_daily(payload: Any) -> tuple[DailyConsumption, ...]:
    """Parse ``/cups/{cups}/consumption-daily``, oldest day first."""

    if not isinstance(payload, Sequence) or isinstance(payload, str | bytes):
        raise NibaPayloadError("Daily consumption response must be a list")

    days: list[DailyConsumption] = []
    for item in payload:
        if not isinstance(item, Mapping):
            raise NibaPayloadError("Daily consumption item must be an object")
        raw_hours = item.get("hour_measurements")
        hours = [
            HourMeasurement(
                hour=_str_or_none(h.get("hour")),
                active_value=_float_or_none(h.get("active_value")),
                out_active_value=_float_or_none(h.get("out_active_value")),
                reactive_value=_float_or_none(h.get("reactive_value")),
            )
            for h in (raw_hours if isinstance(raw_hours, Sequence) else [])
            if isinstance(h, Mapping)
        ]
        days.append(
            DailyConsumption(
                date=_str_or_none(item.get("date")),
                total_active_value=_float_or_none(item.get("total_active_value")),
                total_out_active_value=_float_or_none(
                    item.get("total_out_active_value")
                ),
                total_reactive_value=_float_or_none(item.get("total_reactive_value")),
                daily_consumption_amount=_float_or_none(
                    item.get("daily_consumption_amount")
                ),
                hours=tuple(hours),
                raw=item,
            )
        )
    # Niba answers newest first; chronological order is what callers expect.
    return tuple(sorted(days, key=lambda d: d.date or ""))


def parse_consumption_monthly(payload: Any) -> tuple[MonthlyConsumption, ...]:
    """Parse ``/cups/{cups}/consumption-monthly``, oldest month first."""

    if not isinstance(payload, Sequence) or isinstance(payload, str | bytes):
        raise NibaPayloadError("Monthly consumption response must be a list")

    months = [
        MonthlyConsumption(
            date=_str_or_none(item.get("date")),
            consumption_value=_float_or_none(item.get("consumption_value")),
            estimated_consumption_value=_float_or_none(
                item.get("estimated_consumption_value")
            ),
            consumption_day_avg=_float_or_none(item.get("consumption_day_avg")),
            self_consumption_energy=_float_or_none(item.get("self_consumption_energy")),
            raw=item,
        )
        for item in payload
        if isinstance(item, Mapping)
    ]
    return tuple(sorted(months, key=lambda m: m.date or ""))


def parse_contracts(payload: Any) -> tuple[Contract, ...]:
    """Parse ``/contracts``."""

    if not isinstance(payload, Sequence) or isinstance(payload, str | bytes):
        raise NibaPayloadError("Contracts response must be a list")

    contracts: list[Contract] = []
    for item in payload:
        if not isinstance(item, Mapping):
            raise NibaPayloadError("Contract item must be an object")
        product = item.get("product")
        product = product if isinstance(product, Mapping) else {}
        address = item.get("address")
        address = address if isinstance(address, Mapping) else {}
        contracts.append(
            Contract(
                cups=_str_or_none(item.get("cups")),
                status=_str_or_none(item.get("status")),
                contract_number=_str_or_none(item.get("contract_number")),
                family=_str_or_none(product.get("family")),
                town=_str_or_none(address.get("town")),
                raw=item,
            )
        )
    return tuple(contracts)


def parse_balance(payload: Mapping[str, Any]) -> Balance:
    """Parse ``/balances``."""

    return Balance(
        amount=_float_or_none(payload.get("amount")),
        pending_amount=_float_or_none(payload.get("pending_amount")),
        total_loaded=_float_or_none(payload.get("total_loaded")),
        total_spent=_float_or_none(payload.get("total_spent")),
        solar_battery=_float_or_none(payload.get("solar_battery")),
        raw=payload,
    )


class NibaApiClient:
    """Async client for confirmed Niba API endpoints.

    Works with a pasted token, with the account's email and password, or with
    both. With credentials it logs in on its own: before the first request,
    when the token is about to expire, and once more if Niba rejects it.
    ``on_token`` is told about every new token so it can be stored.
    """

    def __init__(
        self,
        session: HttpSession,
        token: str | None = None,
        *,
        email: str | None = None,
        password: str | None = None,
        on_token: Callable[[str], None] | None = None,
        base_url: str = API_BASE_URL,
    ) -> None:
        """Store the injected HTTP session and whatever credentials there are."""

        self._session = session
        self._email = email.strip() if email else None
        self._password = password or None
        if not token and not self.has_credentials:
            raise NibaAuthError("Missing token and credentials")
        self._token: str | None = normalize_token(token) if token else None
        self.on_token = on_token
        self._base_url = base_url.rstrip("/")
        self._login_lock = asyncio.Lock()

    @property
    def has_credentials(self) -> bool:
        """Return whether the client can log in by itself."""

        return bool(self._email and self._password)

    @property
    def token(self) -> str | None:
        """Return the token in use, if any yet."""

        return self._token

    async def login(self) -> str:
        """Log in with email and password and keep the token Niba returns."""

        if not self.has_credentials:
            raise NibaAuthError("No email and password to log in with")
        payload = await self._request(
            "post",
            "/users/login",
            json={"email": self._email, "password": self._password},
            auth=False,
        )
        token = payload.get("token") if isinstance(payload, Mapping) else None
        if not isinstance(token, str) or not token:
            raise NibaPayloadError("Login response has no token")
        self._token = normalize_token(token)
        _LOGGER.debug("Logged in to Niba; new token expires %s", self._expires_at())
        if self.on_token is not None:
            self.on_token(self._token)
        return self._token

    async def ensure_token(self) -> None:
        """Log in if there is no usable token and credentials allow it."""

        if not self.has_credentials or not self._needs_login():
            return
        async with self._login_lock:
            # Another request may have logged in while this one waited.
            if self._needs_login():
                await self.login()

    def _expires_at(self) -> datetime | None:
        if not self._token:
            return None
        try:
            return decode_token(self._token).expires_at
        except NibaAuthError:
            return None

    def _needs_login(self) -> bool:
        if not self._token:
            return True
        expires_at = self._expires_at()
        return (
            expires_at is not None
            and expires_at - datetime.now(UTC) <= TOKEN_RENEW_MARGIN
        )

    @property
    def token_info(self) -> TokenInfo:
        """Return decoded JWT metadata."""

        if not self._token:
            raise NibaAuthError("Not logged in yet")
        return decode_token(self._token)

    async def get_user(self) -> User:
        """Fetch and parse the current user."""

        payload = await self._get("/users/me")
        if not isinstance(payload, Mapping):
            raise NibaPayloadError("User response must be an object")
        return parse_user(payload)

    async def get_consumption_daily(
        self, cups: str, date_start: date, date_end: date
    ) -> tuple[DailyConsumption, ...]:
        """Fetch hourly consumption for a date range (both ends inclusive)."""

        cups = normalize_cups(cups)
        return parse_consumption_daily(
            await self._get(
                f"/cups/{cups}/consumption-daily",
                {
                    "date_start": date_start.isoformat(),
                    "date_end": date_end.isoformat(),
                },
            )
        )

    async def get_consumption_monthly(
        self, cups: str, date_start: date, date_end: date
    ) -> tuple[MonthlyConsumption, ...]:
        """Fetch monthly consumption totals for a date range."""

        cups = normalize_cups(cups)
        return parse_consumption_monthly(
            await self._get(
                f"/cups/{cups}/consumption-monthly",
                {
                    "date_start": date_start.isoformat(),
                    "date_end": date_end.isoformat(),
                },
            )
        )

    async def get_contracts(self) -> tuple[Contract, ...]:
        """Fetch and parse the user's supply contracts."""

        return parse_contracts(await self._get("/contracts"))

    async def discover_cups(self) -> str | None:
        """Return the CUPS of the first active electricity contract.

        Niba's own frontend never asks for a CUPS: it reads ``cups`` from the
        contract. Using that as the source of truth avoids a stale or mistyped
        value causing ``value_error.cups_not_found``.
        """

        contracts = await self.get_contracts()
        for contract in contracts:
            if contract.is_active_electricity and contract.cups:
                return normalize_cups(contract.cups)
        for contract in contracts:
            if contract.cups:
                return normalize_cups(contract.cups)
        return None

    async def get_bills(self, cups: str) -> tuple[Bill, ...]:
        """Fetch and parse historical bills for a CUPS."""

        cups = normalize_cups(cups)
        return parse_bills(await self._get(f"/cups/{cups}/bills"))

    async def get_consumption_period(self, cups: str) -> ConsumptionPeriod:
        """Fetch and parse current billing-period consumption for a CUPS."""

        cups = normalize_cups(cups)
        payload = await self._get(f"/cups/{cups}/consumption-period")
        if not isinstance(payload, Mapping):
            raise NibaPayloadError("Consumption period response must be an object")
        return parse_consumption_period(payload)

    async def get_balance(self) -> Balance:
        """Fetch and parse wallet and solar battery balances."""

        payload = await self._get("/balances")
        # Logged at debug level because "solar_battery" has been seen mirroring
        # "amount"; the raw payload is the only way to tell them apart.
        _LOGGER.debug("Raw /balances payload: %s", payload)
        if not isinstance(payload, Mapping):
            raise NibaPayloadError("Balance response must be an object")
        return parse_balance(payload)

    async def fetch_data(self, cups: str) -> NibaData:
        """Fetch all confirmed Niba resources used by the integration."""

        user, bills, consumption_period, balance = await asyncio.gather(
            self.get_user(),
            self.get_bills(cups),
            self.get_consumption_period(cups),
            self.get_balance(),
        )
        return NibaData(
            user=user,
            bills=bills,
            consumption_period=consumption_period,
            balance=balance,
        )

    async def validate_token(self) -> User:
        """Validate credentials by calling Niba's user endpoint."""

        return await self.get_user()

    async def _get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        await self.ensure_token()
        try:
            return await self._request("get", path, params=params)
        except NibaAuthError:
            if not self.has_credentials:
                raise
        # Rejected before its expiry (revoked, or a new login elsewhere):
        # log in once more and retry. A second rejection is final.
        async with self._login_lock:
            await self.login()
        return await self._request("get", path, params=params)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: Mapping[str, Any] | None = None,
        auth: bool = True,
    ) -> Any:
        headers = {"accept": "application/json"}
        if auth:
            if not self._token:
                raise NibaAuthError("Not logged in to Niba")
            headers["authorization"] = f"token {self._token}"
        url = f"{self._base_url}{path}"
        # Never log the body: on /users/login it carries the password.
        _LOGGER.debug("%s %s %s", method.upper(), path, params or "")
        kwargs: dict[str, Any] = {"headers": headers}
        if params:
            kwargs["params"] = dict(params)
        if json is not None:
            kwargs["json"] = dict(json)
        try:
            async with getattr(self._session, method)(url, **kwargs) as response:
                if response.status in (401, 403) or (
                    not auth and response.status in (400, 404, 422)
                ):
                    raise NibaAuthError(
                        "Niba rejected the email or password"
                        if not auth
                        else f"Niba rejected the token on {path}"
                    )
                if response.status >= 400:
                    text = await response.text()
                    # The path matters: a 404 on /cups/... means the CUPS is
                    # not the one Niba has, which is not obvious from the body.
                    raise NibaApiError(
                        f"Niba API error {response.status} on {path}: {text}"
                    )
                return await response.json()
        except NibaApiError:
            raise
        except Exception as err:
            raise NibaApiError(f"Error communicating with Niba API on {path}") from err


CARD_BILLS = 24
"""Bills sent to the dashboard card: two years is plenty for a chart."""


def _r(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def card_payload(data: NibaData) -> dict[str, Any]:
    """Return the JSON-ready snapshot the dashboard card draws.

    Kept here, free of Home Assistant, so the shape the frontend depends on is
    tested without a running instance. Amounts are euros and energy is kWh.
    """

    period = data.consumption_period
    balance = data.balance
    return {
        "period": (
            {
                "start": period.start_at,
                "last_data": period.date_last_data or period.end_at,
                "elapsed_days": period.elapsed_days,
                "kwh": _r(period.consumption_value),
                "amount": _r(period.consumption_amount),
                "estimated_kwh": _r(period.estimated_consumption_value),
                "estimated_amount": _r(period.estimated_consumption_amount),
                "daily_kwh": _r(period.daily_average_value, 3),
                "daily_amount": _r(period.daily_average_amount, 3),
                "previous_comparison": _r(
                    period.previous_period_comparison * 100
                    if period.previous_period_comparison is not None
                    else None,
                    1,
                ),
            }
            if period
            else None
        ),
        "balance": (
            {
                "amount": _r(balance.amount),
                "solar_battery": _r(balance.solar_battery),
                "pending": _r(balance.pending_amount),
                "total_loaded": _r(balance.total_loaded),
                "total_spent": _r(balance.total_spent),
            }
            if balance
            else None
        ),
        "bills": [
            {
                "code": bill.billing_code or bill.id,
                "start": bill.start_at,
                "end": bill.end_at,
                "status": bill.status,
                "kwh": _r(bill.act_total_consumption),
                "total": _r(bill.total_amount),
                "base": _r(bill.base_amount),
                "tax": _r(bill.tax_amount),
                "power": _r(bill.term_power),
                "energy": _r(bill.nm_term_ener),
                "rental": _r(bill.nm_rental_amount),
                "self_consumption_discount": _r(bill.self_consumption_discount),
                "wallet_surplus": _r(bill.wallet_surplus),
            }
            for bill in data.sorted_bills[:CARD_BILLS]
        ],
        "days": [
            {
                "date": day.date,
                "kwh": _r(day.active_kwh, 3),
                "export_kwh": _r(day.export_kwh, 3),
                "amount": _r(day.daily_consumption_amount),
                "hours": [_r(h.active_value, 3) for h in day.hours],
            }
            for day in data.recent_days
            if day.date and day.has_data
        ],
        "self_consumption": data.has_self_consumption,
        "token_expires_at": (
            data.token_expires_at.isoformat() if data.token_expires_at else None
        ),
    }


def _base64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    # Niba returns monetary fields as [amount, "EUR"]
    if isinstance(value, (list, tuple)) and value:
        value = value[0]
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _date_or_none(value: Any) -> date | None:
    """Parse a Niba date string, tolerating a full ISO timestamp."""

    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
