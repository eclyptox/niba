"""End-to-end tests: set up the integration and inspect the entities."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.niba.api import (
    NibaData,
    parse_balance,
    parse_bills,
    parse_consumption_daily,
    parse_consumption_period,
    parse_user,
)
from custom_components.niba.const import CONF_CUPS, CONF_TOKEN, DOMAIN

CUPS = "ES0021000000000000AA"


@pytest.fixture(autouse=True)
def stub_statistics_import():
    """Stub out the statistics import that setting up the entry triggers.

    It writes through the recorder's executor, which races the recorder
    shutdown at the end of a test. tests/test_niba_statistics.py covers it.
    """

    with patch(
        "custom_components.niba.coordinator.async_import_statistics",
        new_callable=AsyncMock,
    ):
        yield


def _niba_data(consumption: float = 406.04) -> NibaData:
    return NibaData(
        user=parse_user({"email": "a@b.c"}),
        bills=parse_bills(
            [
                {
                    "id": "1",
                    "billing_code": "F-1",
                    "start_at": "2026-03-01",
                    "end_at": "2026-03-31",
                    "act_total_consumption": 100,
                    "total_amount": [17.34, "EUR"],
                    "base_amount": [14.33, "EUR"],
                    "tax_amount": [3.01, "EUR"],
                    "nm_rental_amount": [0.8, "EUR"],
                    "status": "PAID",
                }
            ]
        ),
        consumption_period=parse_consumption_period(
            {
                "consumption_value": consumption,
                "consumption_amount": [72.90, "EUR"],
                "estimated_consumption_amount": [30.0, "EUR"],
                "previous_period_comparison": 0.125,
                "start_at": "2026-08-01",
                "end_at": "2026-09-02",
                "date_last_data": "2026-09-02",
            }
        ),
        balance=parse_balance({"amount": [9.51, "EUR"], "solar_battery": [3.2, "EUR"]}),
    )


async def _setup(
    hass: HomeAssistant, data: Any = None, days: tuple = ()
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "eyJtoken", CONF_CUPS: CUPS},
        title=f"Niba {CUPS}",
    )
    entry.add_to_hass(hass)
    client = AsyncMock()
    data = data if data is not None else _niba_data()
    client.fetch_data.return_value = data
    client.get_user.return_value = data.user
    client.get_consumption_period.return_value = data.consumption_period
    client.get_balance.return_value = data.balance
    client.get_consumption_daily.return_value = days
    with (
        patch("custom_components.niba.api.NibaApiClient", return_value=client),
        # Avoid creating a real aiohttp session: the client is mocked anyway.
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=MagicMock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_setup_creates_every_declared_sensor(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    from custom_components.niba.sensor import SENSORS

    await _setup(hass)

    states = [s for s in hass.states.async_all("sensor") if "niba" in s.entity_id]
    assert len(states) == len(SENSORS)


async def test_sensor_values_come_from_the_coordinator(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)

    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_consumo_periodo_actual").state
        == "406.04"
    )
    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_saldo_monedero").state
        == "9.51"
    )
    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_ultima_factura").state
        == "17.34"
    )
    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_consumo_acumulado").state
        == "506.04"
    )


async def test_percentage_sensor_is_scaled(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)

    state = hass.states.get(
        "sensor.niba_es0021000000000000aa_comparacion_periodo_anterior"
    )
    assert state.state == "12.5"


async def test_last_bill_exposes_its_period_as_attributes(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)

    state = hass.states.get("sensor.niba_es0021000000000000aa_ultima_factura")
    assert state.attributes["billing_code"] == "F-1"
    assert state.attributes["periodo"] == "2026-03-01 - 2026-03-31"
    assert state.attributes["estado"] == "PAID"


async def test_accumulated_sensor_feeds_the_energy_dashboard(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    state = hass.states.get("sensor.niba_es0021000000000000aa_consumo_acumulado")
    assert state.attributes["state_class"] == SensorStateClass.TOTAL_INCREASING
    assert state.attributes["unit_of_measurement"] == "kWh"


async def test_missing_payload_sections_do_not_break_the_sensors(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """Every value_fn must tolerate a payload without period or balance."""

    empty = NibaData(
        user=parse_user({}), bills=(), consumption_period=None, balance=None
    )
    await _setup(hass, data=empty)

    states = [s for s in hass.states.async_all("sensor") if "niba" in s.entity_id]
    assert states, "sensors should still be created"
    assert all(s.state != STATE_UNAVAILABLE for s in states)


async def test_daily_average_sensors_expose_nibas_own_figures(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_consumo_medio_diario").state
        == "12.69"
    )
    assert (
        hass.states.get("sensor.niba_es0021000000000000aa_importe_medio_diario").state
        == "2.28"
    )


async def test_period_attributes_include_the_day_count(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    state = None
    await _setup(hass)
    state = hass.states.get("sensor.niba_es0021000000000000aa_consumo_periodo_actual")

    assert state.attributes["dias_transcurridos"] == 32
    assert "dias_restantes" not in state.attributes, "end_at is today, not the close"


async def test_last_bill_exposes_the_full_breakdown(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)

    attrs = hass.states.get(
        "sensor.niba_es0021000000000000aa_ultima_factura"
    ).attributes
    assert attrs["base_imponible"] == 14.33
    assert attrs["impuestos"] == 3.01
    assert attrs["alquiler_contador"] == 0.8


async def test_token_expiry_sensor_is_a_diagnostic_timestamp(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    from homeassistant.helpers import entity_registry as er

    await _setup(hass)

    entity_id = "sensor.niba_es0021000000000000aa_caducidad_del_token"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["device_class"] == "timestamp"
    assert "state_class" not in state.attributes

    entry = er.async_get(hass).async_get(entity_id)
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_unload_makes_the_entities_unavailable(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = await _setup(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    states = [s for s in hass.states.async_all("sensor") if "niba" in s.entity_id]
    assert states
    assert all(s.state == STATE_UNAVAILABLE for s in states)


async def test_every_sensor_declares_a_state_class(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    """Without a state_class Home Assistant keeps no long-term statistics.

    Device classes that accept none (TIMESTAMP) are exempt.
    """

    from homeassistant.components.sensor.const import DEVICE_CLASS_STATE_CLASSES

    from custom_components.niba.sensor import SENSORS

    missing = [
        d.key
        for d in SENSORS
        if d.state_class is None
        and DEVICE_CLASS_STATE_CLASSES.get(d.device_class, {"any"})
    ]
    assert not missing


async def test_state_classes_are_valid_for_their_device_class(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """Check each description against Home Assistant's own compatibility map."""

    from homeassistant.components.sensor.const import DEVICE_CLASS_STATE_CLASSES

    from custom_components.niba.sensor import SENSORS

    invalid = []
    for d in SENSORS:
        if d.device_class is None:
            continue
        allowed = DEVICE_CLASS_STATE_CLASSES.get(d.device_class, set())
        ok = d.state_class is None if not allowed else d.state_class in allowed
        if not ok:
            invalid.append((d.key, d.device_class, d.state_class))
    assert not invalid


async def test_monetary_sensors_report_statistics(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)

    for entity_id in (
        "sensor.niba_es0021000000000000aa_saldo_monedero",
        "sensor.niba_es0021000000000000aa_bateria_solar",
        "sensor.niba_es0021000000000000aa_ultima_factura",
        "sensor.niba_es0021000000000000aa_importe_estimado_fin_de_periodo",
    ):
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.attributes["state_class"] == SensorStateClass.TOTAL, entity_id


DAYS = parse_consumption_daily(
    [
        {
            "date": "2026-09-01",
            "total_active_value": 10.5,
            "total_out_active_value": 2.25,
            "daily_consumption_amount": 1.9,
            "hour_measurements": [
                {"hour": "00:00", "active_value": 0.5},
                {"hour": "21:00", "active_value": 1.75},
            ],
        }
    ]
)
SENSOR = "sensor.niba_es0021000000000000aa_"


async def test_last_day_sensors_show_the_latest_readings(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass, days=DAYS)

    state = hass.states.get(f"{SENSOR}consumo_ultimo_dia")
    assert state.state == "10.5"
    assert state.attributes["fecha"] == "2026-09-01"
    assert state.attributes["hora_punta"] == "21:00"
    assert state.attributes["importe"] == 1.9
    assert hass.states.get(f"{SENSOR}vertido_ultimo_dia").state == "2.25"


async def test_export_sensor_is_left_out_without_self_consumption(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    data = _niba_data()
    data = NibaData(
        user=data.user,
        bills=data.bills,
        consumption_period=data.consumption_period,
        balance=parse_balance({"amount": 4}),
    )
    await _setup(hass, data=data)

    assert hass.states.get(f"{SENSOR}vertido_ultimo_dia") is None
    assert hass.states.get(f"{SENSOR}consumo_ultimo_dia") is not None


async def test_refresh_button_refreshes_everything(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data

    with patch.object(
        coordinator, "async_refresh_everything", new_callable=AsyncMock
    ) as refresh:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.niba_es0021000000000000aa_actualizar_ahora"},
            blocking=True,
        )

    refresh.assert_awaited_once()


class _Connection:
    """Just enough of websocket_api.ActiveConnection for the handler.

    The real one through ``hass_ws_client`` leaves aiohttp's DNS resolver
    thread behind, which the test harness reports as a lingering thread.
    """

    def __init__(self) -> None:
        self.subscriptions: dict[int, Any] = {}
        self.results: list[int] = []
        self.errors: list[tuple[int, str]] = []
        self.events: list[dict[str, Any]] = []

    def send_result(self, msg_id: int, result: Any = None) -> None:
        self.results.append(msg_id)

    def send_error(self, msg_id: int, code: str, message: str) -> None:
        self.errors.append((msg_id, code))

    def send_message(self, message: Any) -> None:
        self.events.append(message["event"])


def _subscribe(hass: HomeAssistant, connection: _Connection, **msg: Any) -> None:
    from custom_components.niba.card import ws_subscribe

    ws_subscribe(hass, connection, {"id": 1, "type": "niba/subscribe", **msg})


async def test_card_subscription_pushes_the_snapshot(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = await _setup(hass, days=DAYS)
    connection = _Connection()

    _subscribe(hass, connection)

    assert connection.results == [1]
    event = connection.events[-1]
    assert event["entry_id"] == entry.entry_id
    assert event["cups"] == CUPS
    assert event["available"] is True
    assert event["period"]["kwh"] == 406.04
    assert event["bills"][0]["total"] == 17.34
    assert event["days"][0]["kwh"] == 10.5
    assert event["entities"]["refresh"] == (
        "button.niba_es0021000000000000aa_actualizar_ahora"
    )
    assert event["entities"]["balance_amount"] == f"{SENSOR}saldo_monedero"

    # Every refresh pushes a fresh snapshot, until the card unsubscribes.
    await entry.runtime_data.async_refresh()
    assert len(connection.events) == 2
    connection.subscriptions[1]()
    await entry.runtime_data.async_refresh()
    assert len(connection.events) == 2


async def test_card_subscription_reports_an_unknown_entry(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    await _setup(hass)
    connection = _Connection()

    _subscribe(hass, connection, entry_id="nope")

    assert connection.errors == [(1, "not_found")]
    assert connection.subscriptions == {}


async def test_the_websocket_command_is_registered(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    from homeassistant.components.websocket_api import DOMAIN as WS_DOMAIN

    await _setup(hass)

    assert "niba/subscribe" in hass.data[WS_DOMAIN]


async def test_diagnostics_keep_payloads_but_drop_personal_data(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    from custom_components.niba.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = await _setup(hass)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    text = str(diagnostics)
    assert "eyJtoken" not in text
    assert CUPS not in text
    assert "a@b.c" not in text
    assert diagnostics["payloads"]["consumption_period"]["consumption_value"] == 406.04
    assert diagnostics["derived"]["balance"]["amount"] == 9.51


async def test_the_card_is_served_when_the_frontend_is_loaded(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    from custom_components.niba import card

    hass.config.components.add("frontend")
    http = MagicMock()
    http.async_register_static_paths = AsyncMock()
    hass.http = http
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await card.async_setup_card(hass)
        await card.async_setup_card(hass)

    http.async_register_static_paths.assert_awaited_once()
    (config,) = http.async_register_static_paths.await_args.args[0]
    assert config.url_path == "/niba_static/niba-card.js"
    assert card.CARD_FILE.is_file()
    add_js.assert_called_once()
    assert add_js.call_args.args[1].startswith("/niba_static/niba-card.js?v=")
