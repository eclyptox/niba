"""Tests for logging in with email and password (no Home Assistant needed).

Since late 2026 Niba's tokens last 16 hours, so with credentials the client
logs in by itself: before the first request, near expiry, and once more if a
token is rejected early.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import json
from typing import Any

import pytest

from custom_components.niba.api import NibaApiClient, NibaAuthError, NibaPayloadError


def _jwt(expires_in: timedelta, email: str = "a@b.c") -> str:
    exp = int((datetime.now(UTC) + expires_in).timestamp())
    parts = []
    for item in ({"alg": "HS256"}, {"email": email, "exp": exp}, b"sig"):
        raw = item if isinstance(item, bytes) else json.dumps(item).encode()
        parts.append(base64.urlsafe_b64encode(raw).rstrip(b"=").decode())
    return ".".join(parts)


class _Response:
    def __init__(self, status: int, payload: Any = None) -> None:
        self.status = status
        self._payload = payload

    async def json(self) -> Any:
        return self._payload

    async def text(self) -> str:
        return json.dumps(self._payload)


class _Request:
    def __init__(self, response: _Response) -> None:
        self._response = response

    async def __aenter__(self) -> _Response:
        await asyncio.sleep(0)
        return self._response

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Niba:
    """Fake Niba: hands out fresh tokens and accepts only the current one."""

    def __init__(
        self, password: str = "secret", lifetime: timedelta = timedelta(hours=16)
    ) -> None:
        self.password = password
        self.lifetime = lifetime
        self.current: str | None = None
        self.logins: list[dict[str, Any]] = []
        self.gets: list[str] = []
        self.revoked = False

    def post(self, url: str, **kwargs: Any) -> _Request:
        assert url.endswith("/users/login")
        assert "authorization" not in kwargs["headers"]
        body = kwargs["json"]
        self.logins.append(body)
        if body["password"] != self.password:
            return _Request(_Response(401, {"detail": "invalid"}))
        # A different expiry per login, so every token is distinct.
        self.current = _jwt(self.lifetime + timedelta(seconds=len(self.logins)))
        self.revoked = False
        return _Request(_Response(200, {"token": self.current}))

    def get(self, url: str, **kwargs: Any) -> _Request:
        self.gets.append(url)
        token = kwargs["headers"]["authorization"].removeprefix("token ")
        if self.revoked or token != self.current:
            return _Request(_Response(401, {"detail": "expired"}))
        return _Request(_Response(200, {"email": "a@b.c"}))


def _client(niba: _Niba, token: str | None = None, **kwargs: Any) -> NibaApiClient:
    return NibaApiClient(niba, token, email=" a@b.c ", password="secret", **kwargs)


async def test_logs_in_before_the_first_request() -> None:
    niba = _Niba()
    seen: list[str] = []
    client = _client(niba, on_token=seen.append)

    user = await client.get_user()

    assert user.email == "a@b.c"
    assert niba.logins == [{"email": "a@b.c", "password": "secret"}]
    assert seen == [niba.current]
    assert client.token == niba.current


async def test_reuses_the_token_while_it_is_fresh() -> None:
    niba = _Niba()
    client = _client(niba)

    await client.get_user()
    await client.get_user()

    assert len(niba.logins) == 1
    assert len(niba.gets) == 2


async def test_logs_in_again_when_the_token_is_about_to_expire() -> None:
    niba = _Niba()
    niba.current = _jwt(timedelta(minutes=20))
    client = _client(niba, token=niba.current)

    await client.get_user()

    assert len(niba.logins) == 1, "under an hour left must trigger a new login"


async def test_a_rejected_token_is_renewed_once_and_retried() -> None:
    niba = _Niba()
    client = _client(niba)
    await client.get_user()

    niba.revoked = True
    await client.get_user()

    assert len(niba.logins) == 2


async def test_parallel_requests_share_a_single_login() -> None:
    niba = _Niba()
    client = _client(niba)

    await asyncio.gather(*(client.get_user() for _ in range(4)))

    assert len(niba.logins) == 1


async def test_a_wrong_password_is_an_auth_error() -> None:
    niba = _Niba(password="other")
    client = _client(niba)

    with pytest.raises(NibaAuthError, match="email or password"):
        await client.get_user()


async def test_without_credentials_a_rejected_token_is_final() -> None:
    niba = _Niba()
    niba.current = "different"
    client = NibaApiClient(niba, _jwt(timedelta(hours=5)))

    with pytest.raises(NibaAuthError, match="rejected the token"):
        await client.get_user()
    assert niba.logins == []


async def test_a_login_answer_without_token_is_a_payload_error() -> None:
    class _NoToken(_Niba):
        def post(self, url: str, **kwargs: Any) -> _Request:
            return _Request(_Response(200, {"ok": True}))

    with pytest.raises(NibaPayloadError):
        await _client(_NoToken()).login()


def test_a_client_needs_a_token_or_credentials() -> None:
    with pytest.raises(NibaAuthError):
        NibaApiClient(_Niba(), None)
    with pytest.raises(NibaAuthError):
        NibaApiClient(_Niba(), None, email="a@b.c")
