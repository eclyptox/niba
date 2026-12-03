"""Tests for the data the dashboard card and the new sensors derive.

Pure functions in api.py: no Home Assistant needed.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
import json

from custom_components.niba.api import (
    CARD_BILLS,
    NibaData,
    card_payload,
    parse_balance,
    parse_bills,
    parse_consumption_daily,
    parse_consumption_period,
    parse_user,
)


def _day(day: str, hours: list[float], export: float = 0.0, **extra) -> dict:
    return {
        "date": day,
        "hour_measurements": [
            {"hour": f"{h:02d}:00", "active_value": v, "out_active_value": export / 24}
            for h, v in enumerate(hours)
        ],
        **extra,
    }


def _bill(code: str, start: str, end: str, total: float, **extra) -> dict:
    return {
        "billing_code": code,
        "start_at": start,
        "end_at": end,
        "total_amount": [total, "EUR"],
        **extra,
    }


def _data(**overrides) -> NibaData:
    values = {
        "user": parse_user({}),
        "bills": parse_bills(
            [
                _bill("F-1", "2026-09-01", "2026-09-30", 50.0),
                _bill(
                    "F-3", "2026-10-01", "2026-10-31", 60.0, act_total_consumption=300
                ),
                _bill("F-0", "2025-06-01", "2025-06-30", 40.0),
            ]
        ),
        "consumption_period": parse_consumption_period(
            {
                "start_at": "2026-11-01",
                "date_last_data": "2026-11-11",
                "consumption_value": 110.0,
                "consumption_amount": [20.0, "EUR"],
                "previous_period_comparison": -0.08,
            }
        ),
        "balance": parse_balance({"amount": [9.5, "EUR"]}),
        "recent_days": parse_consumption_daily(
            [
                _day("2026-11-10", [0.5] * 24, total_active_value=12.0),
                _day("2026-11-09", [0.25] * 24),
                {"date": "2026-11-11", "hour_measurements": []},
            ]
        ),
    }
    values.update(overrides)
    return NibaData(**values)


def test_bills_are_sorted_newest_first() -> None:
    codes = [b.billing_code for b in _data().sorted_bills]
    assert codes == ["F-3", "F-1", "F-0"]


def test_bills_since_counts_only_periods_ending_after_the_date() -> None:
    data = _data()
    assert data.bills_amount_since(date(2026, 1, 1)) == 110.0
    assert len(data.bills_since(date(2026, 1, 1))) == 2
    assert data.bills_amount_since(date(2027, 1, 1)) is None


def test_last_day_skips_days_niba_has_not_published() -> None:
    day = _data().last_day
    assert day is not None
    assert day.date == "2026-11-10"
    # Niba's own total wins over summing the hours.
    assert day.active_kwh == 12.0


def test_active_kwh_falls_back_to_summing_the_hours() -> None:
    day = _data().recent_days[0]
    assert day.date == "2026-11-09"
    assert day.active_kwh == 6.0


def test_self_consumption_is_detected_from_exports_bills_or_battery() -> None:
    assert not _data().has_self_consumption

    exporting = parse_consumption_daily([_day("2026-11-10", [0.5] * 24, export=2.4)])
    assert _data(recent_days=exporting).has_self_consumption

    surplus = parse_bills(
        [_bill("F", "2026-10-01", "2026-10-31", 1, self_consumption_surplus=3)]
    )
    assert _data(bills=surplus).has_self_consumption

    battery = parse_balance({"amount": 4, "solar_battery": 2})
    assert _data(balance=battery).has_self_consumption


def test_card_payload_is_json_serialisable_and_complete() -> None:
    expires = datetime(2027, 1, 1, tzinfo=UTC)
    payload = card_payload(_data(token_expires_at=expires))

    json.dumps(payload)
    assert payload["period"]["kwh"] == 110.0
    assert payload["period"]["elapsed_days"] == 10
    assert payload["period"]["daily_kwh"] == 11.0
    assert payload["period"]["previous_comparison"] == -8.0
    assert [b["code"] for b in payload["bills"]] == ["F-3", "F-1", "F-0"]
    assert payload["bills"][0]["kwh"] == 300
    # The unpublished day is left out; hours travel for the hourly curve.
    assert [d["date"] for d in payload["days"]] == ["2026-11-09", "2026-11-10"]
    assert len(payload["days"][0]["hours"]) == 24
    assert payload["self_consumption"] is False
    assert payload["token_expires_at"] == expires.isoformat()


def test_card_payload_caps_the_bill_history() -> None:
    bills = parse_bills(
        [
            _bill(
                f"F-{i}",
                f"20{10 + i // 12}-01-01",
                f"20{10 + i // 12}-{i % 12 + 1:02d}-28",
                i,
            )
            for i in range(40)
        ]
    )
    assert len(card_payload(_data(bills=bills))["bills"]) == CARD_BILLS


def test_card_payload_survives_missing_sections() -> None:
    payload = card_payload(
        NibaData(user=parse_user({}), bills=(), consumption_period=None, balance=None)
    )
    assert payload["period"] is None
    assert payload["balance"] is None
    assert payload["bills"] == []
    assert payload["days"] == []
