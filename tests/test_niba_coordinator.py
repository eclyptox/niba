"""Tests for NibaCoordinator, running against a real Home Assistant instance."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import json
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.niba.api import (
    Contract,
    NibaApiError,
    NibaAuthError,
    NibaData,
    parse_balance,
    parse_bills,
    parse_consumption_daily,
    parse_consumption_period,
    parse_user,
)
from custom_components.niba.const import CONF_CUPS, CONF_TOKEN, DOMAIN
from custom_components.niba.coordinator import EVENT_NEW_BILL, NibaCoordinator

CUPS = "ES0021000000000000AA"


@pytest.fixture(autouse=True)
def stub_statistics_import():
    """Keep the background statistics import out of the coordinator tests.

    It runs on the recorder's executor, and a task still in flight when the
    test tears the recorder down races its sqlite connection being closed.
    `test_statistics_import_rides_the_bills_refresh` covers the wiring.
    """

    with patch(
        "custom_components.niba.coordinator.async_import_statistics",
        new_callable=AsyncMock,
    ) as mock:
        yield mock


class _FakeClient:
    """Client double that records calls and replays scripted payloads."""

    def __init__(
        self,
        bills: list[dict[str, Any]] | None = None,
        period_value: float | None = 10.0,
        error: Exception | None = None,
        cups_not_found: bool = False,
        discovers: str | None = None,
    ) -> None:
        self.bills = bills if bills is not None else []
        self.period_value = period_value
        self.error = error
        self.cups_not_found = cups_not_found
        self.discovers = discovers
        self.bills_calls = 0
        self.period_calls = 0
        self.discover_calls = 0
        self.daily: list[dict[str, Any]] = []
        self.daily_error: Exception | None = None
        self.daily_calls = 0

    async def get_contracts(self):
        return (
            Contract(
                cups=self.discovers,
                status="Active",
                contract_number="1",
                family="Electricity",
                town="DENIA",
                raw={},
            ),
        )

    async def discover_cups(self) -> str | None:
        self.discover_calls += 1
        return self.discovers

    def _maybe_raise(self) -> None:
        if self.error is not None:
            raise self.error
        if self.cups_not_found:
            raise NibaApiError(
                "Niba API error 404 on /cups/X/consumption-period: "
                '{"detail":[{"code":"value_error.cups_not_found"}]}'
            )

    async def get_user(self):
        self._maybe_raise()
        return parse_user({"email": "a@b.c"})

    async def get_bills(self, cups: str):
        self._maybe_raise()
        self.bills_calls += 1
        return parse_bills(self.bills)

    async def get_consumption_period(self, cups: str):
        self._maybe_raise()
        self.period_calls += 1
        return parse_consumption_period({"consumption_value": self.period_value})

    async def get_balance(self):
        self._maybe_raise()
        return parse_balance({"amount": 5})

    async def get_consumption_daily(self, cups: str, date_start, date_end):
        self.daily_calls += 1
        if self.daily_error is not None:
            raise self.daily_error
        return parse_consumption_daily(self.daily)

    async def fetch_data(self, cups: str) -> NibaData:
        return NibaData(
            user=await self.get_user(),
            bills=await self.get_bills(cups),
            consumption_period=await self.get_consumption_period(cups),
            balance=await self.get_balance(),
        )


def _jwt(expires_in: timedelta) -> str:
    exp = int((datetime.now(UTC) + expires_in).timestamp())
    parts = []
    for item in ({"alg": "HS256"}, {"email": "a@b.c", "exp": exp}, b"sig"):
        raw = item if isinstance(item, bytes) else json.dumps(item).encode()
        parts.append(base64.urlsafe_b64encode(raw).rstrip(b"=").decode())
    return ".".join(parts)


def _entry(cups: str = CUPS, token: str = "eyJtoken") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, data={CONF_TOKEN: token, CONF_CUPS: cups}, title="Niba X"
    )


def _coordinator(
    hass: HomeAssistant, client: _FakeClient, token: str = "eyJtoken"
) -> NibaCoordinator:
    entry = _entry(token=token)
    entry.add_to_hass(hass)
    return NibaCoordinator(hass, entry, client)


async def test_long_cups_from_an_existing_entry_is_normalized(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    entry = _entry(f"{CUPS}0F")
    entry.add_to_hass(hass)
    client = _FakeClient()

    coordinator = NibaCoordinator(hass, entry, client)

    assert coordinator._cups == CUPS


async def test_bills_are_cached_between_refresh_windows(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient(bills=[{"id": "1", "act_total_consumption": 100}])
    coordinator = _coordinator(hass, client)

    first = await coordinator._async_update_data()
    second = await coordinator._async_update_data()

    assert client.bills_calls == 1, "bills must not be refetched within 6 hours"
    assert client.period_calls == 2
    assert second.bills == first.bills


async def test_bills_are_refetched_after_the_cache_window(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient(bills=[{"id": "1"}])
    coordinator = _coordinator(hass, client)

    await coordinator._async_update_data()
    coordinator._last_bills_fetch = datetime.now(UTC) - timedelta(hours=7)
    await coordinator._async_update_data()

    assert client.bills_calls == 2


async def test_first_load_records_the_bill_without_notifying(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    events = []
    hass.bus.async_listen(EVENT_NEW_BILL, events.append)
    client = _FakeClient(bills=[{"id": "1", "billing_code": "F-1"}])
    coordinator = _coordinator(hass, client)

    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert events == []
    assert coordinator._known_bill_id == "F-1"


async def test_a_new_bill_fires_the_bus_event(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    events = []
    hass.bus.async_listen(EVENT_NEW_BILL, events.append)
    client = _FakeClient(
        bills=[{"id": "1", "billing_code": "F-1", "end_at": "2026-03-31"}]
    )
    coordinator = _coordinator(hass, client)
    await coordinator._async_update_data()

    client.bills = [
        {"id": "1", "billing_code": "F-1", "end_at": "2026-03-31"},
        {
            "id": "2",
            "billing_code": "F-2",
            "end_at": "2026-04-30",
            "total_amount": [17.34, "EUR"],
        },
    ]
    coordinator._last_bills_fetch = datetime.now(UTC) - timedelta(hours=7)
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["billing_code"] == "F-2"
    assert events[0].data["total_amount"] == 17.34


async def test_rejected_token_triggers_reauth(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    coordinator = _coordinator(hass, _FakeClient(error=NibaAuthError("nope")))

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_api_error_becomes_update_failed(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    coordinator = _coordinator(hass, _FakeClient(error=NibaApiError("boom")))

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_unexpected_error_becomes_update_failed(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    coordinator = _coordinator(hass, _FakeClient(error=RuntimeError("boom")))

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_accumulated_total_never_drops_when_a_period_closes(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """The dip between a closed period and its bill must not look like a reset."""

    client = _FakeClient(
        bills=[{"id": "1", "act_total_consumption": 100}], period_value=10.0
    )
    coordinator = _coordinator(hass, client)
    first = await coordinator._async_update_data()
    assert first.accumulated_consumption == 110.0

    # Niba closes the period: it restarts near zero and the bill is not out yet.
    client.period_value = 0.4
    second = await coordinator._async_update_data()

    assert second.raw_accumulated_consumption == 100.4
    assert second.accumulated_consumption == 110.0


async def test_accumulated_total_grows_again_once_the_bill_lands(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    client = _FakeClient(
        bills=[{"id": "1", "act_total_consumption": 100}], period_value=10.0
    )
    coordinator = _coordinator(hass, client)
    await coordinator._async_update_data()

    client.bills = [
        {"id": "1", "act_total_consumption": 100},
        {"id": "2", "act_total_consumption": 12},
    ]
    client.period_value = 3.0
    coordinator._last_bills_fetch = datetime.now(UTC) - timedelta(hours=7)
    data = await coordinator._async_update_data()

    assert data.accumulated_consumption == 115.0


async def test_seed_accumulated_floor_keeps_the_highest_value(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    coordinator = _coordinator(hass, _FakeClient())

    coordinator.seed_accumulated_floor(None)
    assert coordinator._accumulated_floor is None

    coordinator.seed_accumulated_floor(120.0)
    coordinator.seed_accumulated_floor(80.0)

    assert coordinator._accumulated_floor == 120.0


REAL_CUPS = "ES0021000011349260ME"


async def test_stale_cups_is_replaced_with_the_one_on_the_contract(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """A 404 cups_not_found must recover from /contracts, not just fail."""

    client = _FakeClient(cups_not_found=True, discovers=REAL_CUPS)
    entry = _entry("ES0021999999999999ZZ")
    entry.add_to_hass(hass)
    coordinator = NibaCoordinator(hass, entry, client)

    with pytest.raises(UpdateFailed):
        # The double keeps failing, so the retry fails too; what matters is
        # that the CUPS was rediscovered and persisted.
        await coordinator._async_update_data()

    assert client.discover_calls == 1
    assert coordinator._cups == REAL_CUPS
    assert entry.data[CONF_CUPS] == REAL_CUPS


async def test_recovered_cups_makes_the_retry_succeed(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    class _RecoveringClient(_FakeClient):
        async def get_consumption_period(self, cups: str):
            if cups != REAL_CUPS:
                raise NibaApiError(
                    "Niba API error 404 on /cups/X/consumption-period: "
                    '{"detail":[{"code":"value_error.cups_not_found"}]}'
                )
            return await super().get_consumption_period(cups)

    client = _RecoveringClient(discovers=REAL_CUPS)
    entry = _entry("ES0021999999999999ZZ")
    entry.add_to_hass(hass)
    coordinator = NibaCoordinator(hass, entry, client)

    data = await coordinator._async_update_data()

    assert coordinator._cups == REAL_CUPS
    assert data.consumption_period is not None


async def test_cups_recovery_is_attempted_only_once(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient(cups_not_found=True, discovers=REAL_CUPS)
    entry = _entry("ES0021999999999999ZZ")
    entry.add_to_hass(hass)
    coordinator = NibaCoordinator(hass, entry, client)

    for _ in range(3):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()

    assert client.discover_calls == 1, "must not hammer /contracts every cycle"


async def test_other_api_errors_do_not_trigger_rediscovery(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    client = _FakeClient(error=NibaApiError("boom"), discovers=REAL_CUPS)
    coordinator = _coordinator(hass, client)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert client.discover_calls == 0


async def test_auth_errors_still_trigger_reauth_not_rediscovery(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    client = _FakeClient(error=NibaAuthError("nope"), discovers=REAL_CUPS)
    coordinator = _coordinator(hass, client)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()

    assert client.discover_calls == 0


async def test_rediscovery_that_returns_the_same_cups_does_not_loop(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    client = _FakeClient(cups_not_found=True, discovers=CUPS)
    coordinator = _coordinator(hass, client)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert coordinator._cups == CUPS


async def test_statistics_import_rides_the_bills_refresh(
    recorder_mock: None, hass: HomeAssistant, stub_statistics_import: AsyncMock
) -> None:
    """Hourly readings change once a day, so they follow the bills cadence."""

    client = _FakeClient(bills=[{"id": "1"}])
    coordinator = _coordinator(hass, client)

    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert stub_statistics_import.await_count == 1
    _, passed_client, passed_cups = stub_statistics_import.await_args.args
    assert passed_client is client
    assert passed_cups == CUPS

    # A cycle that reuses the cached bills must not re-import.
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert stub_statistics_import.await_count == 1


async def test_a_failing_statistics_import_does_not_break_the_refresh(
    recorder_mock: None, hass: HomeAssistant, stub_statistics_import: AsyncMock
) -> None:
    stub_statistics_import.side_effect = RuntimeError("recorder exploded")
    client = _FakeClient(bills=[{"id": "1"}])
    coordinator = _coordinator(hass, client)

    data = await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert data.consumption_period is not None


async def test_an_expired_token_goes_to_reauth_without_asking_niba(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    coordinator = _coordinator(hass, client, token=_jwt(timedelta(minutes=-1)))

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()

    assert client.period_calls == 0
    assert client.bills_calls == 0


async def test_a_token_about_to_expire_raises_a_repair_issue(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    coordinator = _coordinator(hass, _FakeClient(), token=_jwt(timedelta(days=3)))

    await coordinator._async_update_data()

    issue_id = f"token_expiring_{coordinator.config_entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "token_expiring"
    assert issue.translation_placeholders["remaining"] in {"2 días", "3 días"}
    assert issue.translation_placeholders["title"] == "Niba X"


async def test_a_fresh_token_clears_the_repair_issue(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    coordinator = _coordinator(hass, _FakeClient(), token=_jwt(timedelta(days=3)))
    await coordinator._async_update_data()
    issue_id = f"token_expiring_{coordinator.config_entry.entry_id}"

    coordinator._token_expires_at = datetime.now(UTC) + timedelta(days=80)
    await coordinator._async_update_data()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_recent_days_ride_the_bills_refresh(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    client.daily = [
        {"date": "2026-11-10", "total_active_value": 12.0, "hour_measurements": []}
    ]
    coordinator = _coordinator(hass, client)

    first = await coordinator._async_update_data()
    second = await coordinator._async_update_data()

    assert client.daily_calls == 1
    assert first.last_day is not None
    assert first.last_day.active_kwh == 12.0
    assert second.recent_days == first.recent_days


async def test_a_daily_readings_error_keeps_the_previous_days(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    client.daily = [
        {"date": "2026-11-10", "total_active_value": 12.0, "hour_measurements": []}
    ]
    coordinator = _coordinator(hass, client)
    await coordinator._async_update_data()

    client.daily_error = NibaApiError("boom")
    await coordinator.async_refresh_everything()

    assert coordinator.last_update_success
    assert coordinator.data.last_day.active_kwh == 12.0


async def test_refresh_everything_refetches_the_bills(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    coordinator = _coordinator(hass, client)
    await coordinator.async_refresh()

    await coordinator.async_refresh_everything()

    assert client.bills_calls == 2
    assert coordinator.last_refreshed is not None


async def test_seeding_the_floor_clamps_the_data_already_loaded(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    """A restart in the gap must not write a dip before the next refresh."""

    client = _FakeClient(bills=[{"id": "1", "act_total_consumption": 100}])
    client.period_value = 2.0
    coordinator = _coordinator(hass, client)
    await coordinator.async_refresh()
    assert coordinator.data.accumulated_consumption == 102.0

    coordinator.seed_accumulated_floor(140.0)

    assert coordinator.data.accumulated_consumption == 140.0


def test_remaining_time_reads_in_hours_under_a_day() -> None:
    from custom_components.niba.coordinator import _remaining_text

    assert _remaining_text(timedelta(hours=16, minutes=30)) == "16 horas"
    assert _remaining_text(timedelta(minutes=20)) == "1 hora"
    assert _remaining_text(timedelta(days=1, hours=5)) == "1 día"
    assert _remaining_text(timedelta(days=6)) == "6 días"


async def test_with_credentials_a_short_token_raises_no_repair_issue(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    client.has_credentials = True
    coordinator = _coordinator(hass, client, token=_jwt(timedelta(hours=10)))

    await coordinator._async_update_data()

    issue_id = f"token_expiring_{coordinator.config_entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_a_renewed_token_is_stored_in_the_entry(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    client = _FakeClient()
    coordinator = _coordinator(hass, client)
    new_token = _jwt(timedelta(hours=16))

    # The coordinator hands the client this callback on creation.
    client.on_token(new_token)

    assert coordinator.config_entry.data[CONF_TOKEN] == new_token
    assert coordinator.token_expires_at is not None
    assert coordinator.token_expires_at > datetime.now(UTC) + timedelta(hours=15)
