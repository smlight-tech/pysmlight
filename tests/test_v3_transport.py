"""API v3 transport: requests, the device's errors, the sign-in and the session cookie."""

from __future__ import annotations

from aiohttp import ClientSession
from multidict import CIMultiDict, CIMultiDictProxy
import pytest

from pysmlight.exceptions import (
    SmlightApiAuthError,
    SmlightApiError,
    SmlightAuthError,
    SmlightConnectionError,
)
from pysmlight.v3.transport import (
    RawResponse,
    Transport,
    api_error,
    digest_response,
    file_path,
    segment,
)

from .v3_device import Answer, FakeDevice


def raw(status: int, body: bytes = b"", **headers: str) -> RawResponse:
    hdrs: CIMultiDict[str] = CIMultiDict()
    for key, value in headers.items():
        hdrs[key.replace("_", "-")] = value
    return RawResponse(status, CIMultiDictProxy(hdrs), body)


def test_digest_response_rfc2617_example() -> None:
    """The worked example of RFC 2617 section 3.5 (MD5, qop=auth)."""
    assert (
        digest_response(
            "Mufasa",
            "Circle Of Life",
            realm="testrealm@host.com",
            nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093",
            nc="00000001",
            cnonce="0a4f113b",
            qop="auth",
            method="GET",
            uri="/dir/index.html",
        )
        == "6629fae49393a05397450978507c4ef1"
    )


def test_path_encoding() -> None:
    assert segment("my script.be") == "my%20script.be"
    assert segment("a/b") == "a%2Fb"
    assert segment(3) == "3"
    assert file_path("img/my icon.svg") == "img/my%20icon.svg"


def test_raw_response_helpers() -> None:
    bare = RawResponse(204)
    assert (len(bare.headers), bare.body, bare.content_type) == (0, b"", None)
    assert raw(200).content_type is None
    assert (
        raw(200, Content_Type="text/plain; charset=utf-8").content_type == "text/plain"
    )
    assert raw(200).filename is None
    plain = raw(200, Content_Disposition='attachment; filename="SLZB-06-backup.smbk"')
    assert plain.filename == "SLZB-06-backup.smbk"
    star = raw(
        200,
        Content_Disposition="inline; filename=\"a_b.mp3\"; filename*=UTF-8''%C3%BCber%20uns.mp3",
    )
    assert star.filename == "über uns.mp3"
    assert raw(200, Content_Disposition="inline").filename is None
    assert raw(200, "ünï".encode()).text == "ünï"
    assert raw(200, b'{"a": [1]}').json() == {"a": [1]}
    with pytest.raises(SmlightConnectionError):
        raw(200, b"<html>").json()


def test_api_error_parsing() -> None:
    err = api_error(
        raw(422, b'{"error":{"code":"invalid_value","field":"nightMode.start"}}')
    )
    assert type(err) is SmlightApiError
    assert (err.status, err.code, err.field, err.message) == (
        422,
        "invalid_value",
        "nightMode.start",
        None,
    )
    assert str(err) == "HTTP 422 invalid_value (nightMode.start)"

    crash = api_error(
        raw(404, b'{"error":{"code":"no_dump"},"telemetry":{"bootCount":4}}')
    )
    assert crash.code == "no_dump"
    assert crash.data["telemetry"] == {"bootCount": 4}

    proxy = api_error(raw(409, b'{"error":{"code":"busy","message":"one at a time"}}'))
    assert str(proxy) == "HTTP 409 busy: one at a time"

    text = api_error(raw(404, b"URL NOT FOUND"))
    assert (text.code, text.message, text.data) == (None, "URL NOT FOUND", None)
    assert api_error(raw(500)).message is None
    odd = api_error(raw(400, b'{"error":{"code":7,"field":null}}'))
    assert (odd.code, odd.field) == (None, None)

    for status, code in (
        (401, "auth_required"),
        (401, "wrong_credentials"),
        (429, "too_many_attempts"),
    ):
        err = api_error(raw(status, f'{{"error":{{"code":"{code}"}}}}'.encode()))
        assert isinstance(err, SmlightApiAuthError)
        assert isinstance(err, SmlightAuthError)
        assert err.code == code
    assert (
        type(api_error(raw(429, b'{"error":{"code":"too_soon"}}'))) is SmlightApiError
    )


async def test_request_headers_and_bodies(fake: FakeDevice) -> None:
    fake.default = Answer(json={"ok": True})
    async with ClientSession() as session:
        t = Transport(fake.host, session, session_token="a" * 32)
        await t.json("PATCH", "/api/v3/leds", json={"disabled": True})
        await t.json("POST", "/api/v3/ota/upload", data=b"\xe9\x00")
        await t.json(
            "GET", "/api/v3/files", params={"path": "/be", "download": False, "x": None}
        )
        await t.json("POST", "/api/v3/x", json=None)
    patch, upload, get, null = fake.seen
    assert patch.headers["Content-Type"] == "application/json"
    assert patch.body == b'{"disabled":true}'
    assert patch.headers["Cookie"] == "SLZB_SID3=" + "a" * 32
    assert patch.headers["X-SLZB-UI"] == "1"
    assert upload.headers["Content-Type"] == "application/octet-stream"
    assert upload.body == b"\xe9\x00"
    assert get.query == {"path": "/be", "download": "0"}
    assert null.body == b"null"


async def test_empty_and_text_answers(fake: FakeDevice) -> None:
    fake.answer(
        "GET",
        "/api/v3/logs",
        body=b"[19.11.2026] WEB3 | up\n",
        content_type="text/plain",
    )
    fake.answer("GET", "/script/webhook", status=204)
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        assert await t.text("GET", "/api/v3/logs") == "[19.11.2026] WEB3 | up\n"
        assert await t.json("GET", "/script/webhook") is None


async def test_refusal_raises(fake: FakeDevice) -> None:
    fake.error("POST", "/api/v3/radios/1/rejoin", 409, "not_router")
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        with pytest.raises(SmlightApiError) as err:
            await t.json("POST", "/api/v3/radios/1/rejoin")
        assert (err.value.status, err.value.code) == (409, "not_router")
        with pytest.raises(SmlightApiError) as missing:
            await t.json("GET", "/api/v3/rf")
        assert (missing.value.status, missing.value.code) == (404, "not_found")


async def test_connection_errors(fake: FakeDevice) -> None:
    host = fake.host
    await fake.close()
    async with ClientSession() as session:
        with pytest.raises(SmlightConnectionError):
            await Transport(host, session).json("GET", "/api/v3/system")


async def test_timeout(fake: FakeDevice) -> None:
    fake.answer("GET", "/api/v3/system", Answer(json={}, delay=1.0))
    async with ClientSession() as session:
        with pytest.raises(SmlightConnectionError):
            await Transport(fake.host, session, timeout=0.1).json(
                "GET", "/api/v3/system"
            )


async def test_own_session() -> None:
    t = Transport("127.0.0.1:1")
    session = t.client_session()
    assert t.client_session() is session
    assert t.close_session
    await t.close()
    assert session.closed
    assert t.session is None
    await t.close()  # nothing left to close


async def test_given_session_stays_open() -> None:
    async with ClientSession() as session:
        t = Transport("127.0.0.1:1", session)
        await t.close()
        assert not session.closed


def test_urls_and_headers() -> None:
    t = Transport("192.168.1.13")
    assert t.base_url == "http://192.168.1.13"
    assert t.ws_url == "ws://192.168.1.13/api/v3/ws"
    assert t.auth_headers() == {}
    assert t.credentials is None
    t.set_credentials("admin", "pw")
    assert t.credentials == ("admin", "pw")
    t.session_token = "b" * 32
    assert t.auth_headers() == {"Cookie": "SLZB_SID3=" + "b" * 32}


async def test_login_sets_and_logout_clears_the_cookie(fake: FakeDevice) -> None:
    fake.password = "secret"
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        await t.login("admin", "secret")
        assert t.session_token in fake.sessions
        assert t.own_session
        assert (await t.json("GET", "/api/v3/auth"))["signedIn"] is True
        await t.logout()
        assert t.session_token is None
        assert not t.own_session
        assert not fake.sessions
    login = fake.requests("POST", "/api/v3/auth/login")[0].json
    assert "password" not in login and "secret" not in str(login)


async def test_login_refused(fake: FakeDevice) -> None:
    fake.password = "secret"
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        with pytest.raises(SmlightApiAuthError) as err:
            await t.login("admin", "wrong")
        assert err.value.code == "wrong_credentials"
        assert t.session_token is None


async def test_login_with_auth_off(fake: FakeDevice) -> None:
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        await t.login("admin", "any")
        assert t.session_token is None


async def test_login_stale_nonce_once(fake: FakeDevice) -> None:
    fake.password = "secret"
    fake.stale_logins = 1
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        await t.login("admin", "secret")
        assert t.session_token in fake.sessions
    assert len(fake.requests("GET", "/api/v3/auth/challenge")) == 2


async def test_login_stale_nonce_twice(fake: FakeDevice) -> None:
    fake.password = "secret"
    fake.stale_logins = 2
    async with ClientSession() as session:
        with pytest.raises(SmlightApiAuthError) as err:
            await Transport(fake.host, session).login("admin", "secret")
    assert err.value.code == "stale_nonce"


async def test_login_bad_challenge(fake: FakeDevice) -> None:
    fake.answer("GET", "/api/v3/auth/challenge", json={"realm": "slzb", "nonce": 5})
    async with ClientSession() as session:
        with pytest.raises(SmlightConnectionError):
            await Transport(fake.host, session).login("admin", "secret")


async def test_signs_in_again_when_the_session_ended(fake: FakeDevice) -> None:
    fake.password = "secret"
    fake.answer("GET", "/api/v3/system", json={"model": "SLZB-06"})
    async with ClientSession() as session:
        t = Transport(fake.host, session, session_token="c" * 32)  # expired
        t.set_credentials("admin", "secret")
        assert await t.json("GET", "/api/v3/system") == {"model": "SLZB-06"}
    assert [(s.method, s.path) for s in fake.seen] == [
        ("GET", "/api/v3/system"),
        ("GET", "/api/v3/auth/challenge"),
        ("POST", "/api/v3/auth/login"),
        ("GET", "/api/v3/system"),
    ]


async def test_no_new_sign_in_without_credentials(fake: FakeDevice) -> None:
    fake.password = "secret"
    async with ClientSession() as session:
        with pytest.raises(SmlightApiAuthError) as err:
            await Transport(fake.host, session).json("GET", "/api/v3/system")
    assert err.value.code == "auth_required"
    assert len(fake.seen) == 1


async def test_no_new_sign_in_for_other_refusals(fake: FakeDevice) -> None:
    fake.error("GET", "/api/v3/system", 401, "wrong_credentials")
    async with ClientSession() as session:
        t = Transport(fake.host, session)
        t.set_credentials("admin", "secret")
        with pytest.raises(SmlightApiAuthError):
            await t.json("GET", "/api/v3/system")
    assert len(fake.seen) == 1


async def test_expired_cookie_clears_the_token(fake: FakeDevice) -> None:
    fake.answer(
        "GET",
        "/api/v3/system",
        json={},
        headers={"Set-Cookie": "SLZB_SID3=; Path=/; Max-Age=0"},
    )
    async with ClientSession() as session:
        t = Transport(fake.host, session, session_token="d" * 32)
        await t.json("GET", "/api/v3/system")
        assert t.session_token is None


async def test_cookie_deleted_with_a_value(fake: FakeDevice) -> None:
    """Max-Age=0 ends the session even when the cookie still carries a value."""
    fake.answer(
        "GET",
        "/api/v3/system",
        json={},
        headers={"Set-Cookie": "SLZB_SID3=" + "e" * 32 + "; Path=/; Max-Age=0"},
    )
    async with ClientSession() as session:
        t = Transport(fake.host, session, session_token="e" * 32)
        await t.json("GET", "/api/v3/system")
        assert t.session_token is None
