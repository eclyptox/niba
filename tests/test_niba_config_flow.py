"""Tests for the Niba config flow."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import json
from unittest.mock import MagicMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.niba.api import (
    NibaApiError,
    NibaAuthError,
    decode_token,
    parse_user,
)
from custom_components.niba.const import (
    CONF_CUPS,
    CONF_TOKEN,
    DOMAIN,
    NIBA_CLIENT_URL,
)

CUPS = "ES0021000000000000AA"
PASSWORD = "secret"
OTHER_CUPS = "ES0021000000000000BB"


@pytest.fixture(autouse=True)
def skip_integration_setup():
    """Keep the flow tests from actually setting up the integration."""

    with (
        patch("custom_components.niba.async_setup_entry", return_value=True),
        # Avoid creating a real aiohttp session: the client is mocked anyway.
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=MagicMock(),
        ),
    ):
        yield


def _jwt(email: str = "a@b.c", *, expired: bool = False) -> str:
    delta = timedelta(days=-1 if expired else 30)
    exp = int((datetime.now(UTC) + delta).timestamp())
    parts = []
    for item in ({"alg": "HS256"}, {"email": email, "exp": exp}, b"sig"):
        raw = item if isinstance(item, bytes) else json.dumps(item).encode()
        parts.append(base64.urlsafe_b64encode(raw).rstrip(b"=").decode())
    return ".".join(parts)


class _FakeClient:
    """Stands in for NibaApiClient in the flow: no HTTP at all."""

    def __init__(self, overrides: dict[str, Exception], login_email: str) -> None:
        self._overrides = overrides
        self._login_email = login_email
        self._token: str | None = None

    def setup(self, token=None, *, email=None, password=None) -> _FakeClient:
        self._token = token
        self._password = password
        return self

    def _maybe_raise(self, name: str) -> None:
        if name in self._overrides:
            raise self._overrides[name]

    @property
    def token_info(self):
        return decode_token(self._token)

    async def login(self) -> str:
        self._maybe_raise("login")
        if self._password != PASSWORD:
            raise NibaAuthError("Niba rejected the email or password")
        self._token = _jwt(self._login_email)
        return self._token

    async def validate_token(self):
        self._maybe_raise("validate_token")
        return parse_user({"email": "a@b.c"})

    async def get_contracts(self):
        self._maybe_raise("get_contracts")
        return ()

    async def get_consumption_period(self, cups: str):
        self._maybe_raise("get_consumption_period")


def _patch_client(login_email: str = "a@b.c", **overrides):
    fake = _FakeClient(overrides, login_email)
    return patch(
        "custom_components.niba.config_flow.NibaApiClient",
        side_effect=lambda session, token=None, **kw: fake.setup(token, **kw),
    )


async def _start_user(hass: HomeAssistant, method: str = "token"):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": method}
    )


async def _start_reauth(hass: HomeAssistant, entry, step: str = "reauth_confirm"):
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _start_reconfigure(
    hass: HomeAssistant, entry, step: str = "reconfigure_token"
):
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _run_flow(hass: HomeAssistant, token: str, cups: str = CUPS):
    result = await _start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: token}
    )
    if result["type"] is not FlowResultType.FORM or result["step_id"] != "cups":
        return result
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUPS: cups}
    )


async def test_full_flow_creates_the_entry(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client():
        result = await _run_flow(hass, _jwt())

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CUPS] == CUPS
    assert result["title"] == f"Niba {CUPS}"


async def test_long_cups_is_normalized_before_being_stored(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    with _patch_client():
        result = await _run_flow(hass, _jwt(), cups=f"  {CUPS.lower()}0f  ")

    assert result["data"][CONF_CUPS] == CUPS


async def test_expired_token_is_rejected_without_calling_niba(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    with _patch_client():
        result = await _run_flow(hass, _jwt(expired=True))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOKEN: "token_expired"}


async def test_malformed_token_is_rejected(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client():
        result = await _run_flow(hass, "not-a-jwt")

    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}


async def test_token_rejected_by_niba(recorder_mock: None, hass: HomeAssistant) -> None:
    with _patch_client(validate_token=NibaAuthError("nope")):
        result = await _run_flow(hass, _jwt())

    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}


async def test_unreachable_api_reports_cannot_connect(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client(validate_token=NibaApiError("down")):
        result = await _run_flow(hass, _jwt())

    assert result["errors"] == {"base": "cannot_connect"}


async def test_unknown_cups_reports_invalid_cups(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client(get_consumption_period=NibaApiError("cups_not_found")):
        result = await _run_flow(hass, _jwt())

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CUPS: "invalid_cups"}


async def test_same_cups_twice_is_aborted(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "eyJ", CONF_CUPS: CUPS},
    ).add_to_hass(hass)

    with _patch_client():
        result = await _run_flow(hass, _jwt())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_a_second_cups_on_the_same_account_is_allowed(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """One Niba account can hold several supply points."""

    MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "eyJ", CONF_CUPS: CUPS},
    ).add_to_hass(hass)

    with _patch_client():
        result = await _run_flow(hass, _jwt(), cups=OTHER_CUPS)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CUPS] == OTHER_CUPS


async def test_reauth_updates_the_stored_token(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)
    new_token = _jwt()

    with _patch_client():
        result = await _start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: new_token}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == new_token


async def test_reauth_rejects_an_expired_token(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)

    with _patch_client():
        result = await _start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: _jwt(expired=True)}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOKEN: "token_expired"}
    assert entry.data[CONF_TOKEN] == "old-token"


async def test_token_steps_expose_the_portal_url_placeholder(
    recorder_mock: None,
    hass: HomeAssistant,
) -> None:
    """Without the placeholder the dialog would show a literal '{url}'."""

    with _patch_client():
        result = await _start_user(hass)
    assert result["description_placeholders"] == {"url": NIBA_CLIENT_URL}

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)
    with _patch_client():
        result = await _start_reauth(hass, entry)

    # Home Assistant adds its own "name" placeholder to reauth flows.
    assert result["description_placeholders"]["url"] == NIBA_CLIENT_URL


async def test_every_placeholder_in_strings_is_provided(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    """Each {placeholder} in strings.json must be filled by the flow."""

    import json
    import pathlib
    import re

    strings = json.loads(
        (
            pathlib.Path(__file__).parent.parent / "custom_components/niba/strings.json"
        ).read_text()
    )

    with _patch_client():
        result = await _start_user(hass)
        provided = set(result["description_placeholders"] or {})
        needed = set(
            re.findall(r"\{(\w+)\}", strings["config"]["step"]["user"]["description"])
        )
        assert needed <= provided

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: _jwt()}
        )
        provided = set(result["description_placeholders"] or {})
        needed = set(
            re.findall(r"\{(\w+)\}", strings["config"]["step"]["cups"]["description"])
        )
        assert needed <= provided


async def test_reconfigure_swaps_the_token_before_it_expires(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)
    new_token = _jwt()

    with _patch_client():
        result = await _start_reconfigure(hass, entry)
        assert result["step_id"] == "reconfigure_token"
        assert result["description_placeholders"]["url"] == NIBA_CLIENT_URL
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: new_token}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_TOKEN] == new_token
    assert entry.data[CONF_CUPS] == CUPS


@pytest.mark.parametrize("start", ["reauth", "reconfigure"])
async def test_a_token_from_another_account_is_refused(
    recorder_mock: None, hass: HomeAssistant, start: str
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)

    with _patch_client():
        if start == "reauth":
            result = await _start_reauth(hass, entry)
        else:
            result = await _start_reconfigure(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: _jwt("someone@else.es")}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOKEN: "wrong_account"}
    assert entry.data[CONF_TOKEN] == "old-token"


async def test_entries_without_an_email_accept_any_account(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CUPS,
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)
    new_token = _jwt("someone@else.es")

    with _patch_client():
        result = await _start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: new_token}
        )

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == new_token


async def test_login_flow_stores_email_password_and_token(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client():
        result = await _start_user(hass, "login")
        assert result["step_id"] == "login"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": " a@b.c ", "password": PASSWORD}
        )
        assert result["step_id"] == "cups"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_CUPS: CUPS}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["email"] == "a@b.c"
    assert result["data"]["password"] == PASSWORD
    assert decode_token(result["data"][CONF_TOKEN]).email == "a@b.c"
    assert result["result"].unique_id == f"a@b.c:{CUPS}"


async def test_a_wrong_password_is_reported(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    with _patch_client():
        result = await _start_user(hass, "login")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "a@b.c", "password": "nope"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_login"}


async def test_reconfigure_moves_a_token_entry_to_email_and_password(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)

    with _patch_client():
        result = await _start_reconfigure(hass, entry, "reconfigure_login")
        # The account email is offered, taken from the entry.
        schema = result["data_schema"].schema
        email_key = next(k for k in schema if k == "email")
        assert email_key.default() == "a@b.c"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "a@b.c", "password": PASSWORD}
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data["password"] == PASSWORD
    assert entry.data[CONF_CUPS] == CUPS
    assert entry.data[CONF_TOKEN] != "old-token"


async def test_login_of_another_account_is_refused(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={CONF_TOKEN: "old-token", CONF_CUPS: CUPS},
    )
    entry.add_to_hass(hass)

    with _patch_client(login_email="someone@else.es"):
        result = await _start_reauth(hass, entry, "reauth_login")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "someone@else.es", "password": PASSWORD}
        )

    assert result["errors"] == {"base": "wrong_account"}
    assert entry.data[CONF_TOKEN] == "old-token"


async def test_pasting_a_token_drops_the_stored_password(
    recorder_mock: None, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"a@b.c:{CUPS}",
        data={
            CONF_TOKEN: "old-token",
            CONF_CUPS: CUPS,
            "email": "a@b.c",
            "password": PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    new_token = _jwt()

    with _patch_client():
        result = await _start_reconfigure(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: new_token}
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_TOKEN: new_token, CONF_CUPS: CUPS}
