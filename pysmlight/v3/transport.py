"""HTTP transport of API v3: JSON in and out, the device's errors, the UI session.

API v3 (``docs/design/web-api-v3.md`` of the firmware) answers with real status codes and
``{"error": {"code", "field"?, "message"?}}``. With the web password set, a request needs the
session cookie ``SLZB_SID3``; the client signs in the way the web UI does: it fetches a
challenge and posts the Digest response of ``POST:/api/v3/auth/login`` (MD5, ``qop=auth``),
so the password never goes over the wire. The cookie is kept here and sent with every request
and the WebSocket handshake (a shared session's cookie jar may refuse cookies of an IP address).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json as jsonlib
import re
import secrets
from typing import Any
from urllib.parse import quote, unquote

from aiohttp import ClientSession, ClientTimeout
from aiohttp.client_exceptions import ClientError

from ..exceptions import SmlightApiAuthError, SmlightApiError, SmlightConnectionError

JsonObject = dict[str, Any]

SESSION_COOKIE = "SLZB_SID3"
LOGIN_PATH = "/api/v3/auth/login"
DEFAULT_TIMEOUT = 30.0
# X-SLZB-UI: 1 passes the device's cross-site check of a change (403 cross_site otherwise) for raw
# uploads and commands without a body; its 401 answers carry no WWW-Authenticate challenge
UI_HEADERS = {"X-SLZB-UI": "1", "Accept": "application/json"}


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def digest_response(
    user: str,
    password: str,
    *,
    realm: str,
    nonce: str,
    nc: str,
    cnonce: str,
    qop: str,
    method: str = "POST",
    uri: str = LOGIN_PATH,
) -> str:
    """The HTTP Digest response (RFC 7616, MD5, qop=auth) the sign-in posts."""
    ha1 = _md5(f"{user}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    return _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")


def segment(value: str | int) -> str:
    """One path segment (a script name with a space, an IEEE address): percent-encoded."""
    return quote(str(value), safe="")


def file_path(path: str) -> str:
    """A path of several segments under a route's ``*``: each segment percent-encoded."""
    return "/".join(segment(p) for p in path.split("/"))


_FILENAME_STAR = re.compile(r"filename\*\s*=\s*UTF-8''([^;]+)", re.IGNORECASE)
_FILENAME = re.compile(r'filename\s*=\s*"([^"]*)"', re.IGNORECASE)


@dataclass
class RawResponse:
    """An answer as it came: downloads, text, the AI proxy, the script webhook."""

    status: int
    # case-insensitive keys when it is an answer (aiohttp's CIMultiDict)
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def content_type(self) -> str | None:
        value = self.headers.get("Content-Type")
        return value.split(";", 1)[0].strip() if value else None

    @property
    def filename(self) -> str | None:
        """The file name of ``Content-Disposition`` (``filename*`` first)."""
        value = self.headers.get("Content-Disposition")
        if not value:
            return None
        if m := _FILENAME_STAR.search(value):
            return unquote(m.group(1).strip())
        if m := _FILENAME.search(value):
            return m.group(1)
        return None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        try:
            return jsonlib.loads(self.body)
        except ValueError as err:
            raise SmlightConnectionError(
                f"Invalid JSON answer (HTTP {self.status})"
            ) from err


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def api_error(resp: RawResponse) -> SmlightApiError:
    """The exception of a refused request (status >= 400)."""
    code = field_name = message = None
    data: Any = None
    if resp.body:
        try:
            data = jsonlib.loads(resp.body)
        except ValueError:
            message = resp.text[:200]
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        err = data["error"]
        code = _str_or_none(err.get("code"))
        field_name = _str_or_none(err.get("field"))
        message = _str_or_none(err.get("message"))
    auth = resp.status == 401 or (resp.status == 429 and code == "too_many_attempts")
    cls = SmlightApiAuthError if auth else SmlightApiError
    return cls(resp.status, code, field=field_name, message=message, data=data)


class _Unset:
    """No JSON body (``None`` is a JSON body: ``null``)."""


UNSET: Any = _Unset()


def _query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


class Transport:
    """The HTTP side of :class:`pysmlight.v3.Api3`."""

    def __init__(
        self,
        host: str,
        session: ClientSession | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        session_token: str | None = None,
    ) -> None:
        self.host = host
        self.session = session
        self.close_session = False
        self.timeout = ClientTimeout(total=timeout)
        # the UI session (cookie SLZB_SID3); may be given to keep a session over restarts
        self.session_token = session_token
        self.own_session = False  # this client signed in for session_token
        self._credentials: tuple[str, str] | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}"

    @property
    def ws_url(self) -> str:
        return f"ws://{self.host}/api/v3/ws"

    @property
    def credentials(self) -> tuple[str, str] | None:
        return self._credentials

    def set_credentials(self, user: str, password: str) -> None:
        """Credentials for a new sign-in when the session ended."""
        self._credentials = (user, password)

    def auth_headers(self) -> dict[str, str]:
        """The cookie of the session, also for the WebSocket handshake."""
        if self.session_token:
            return {"Cookie": f"{SESSION_COOKIE}={self.session_token}"}
        return {}

    def client_session(self) -> ClientSession:
        """The aiohttp session (made here when none was given, closed by :meth:`close`)."""
        if self.session is None:
            self.session = ClientSession()
            self.close_session = True
        return self.session

    async def close(self) -> None:
        if self.session is not None and self.close_session:
            await self.session.close()
            self.session = None
            self.close_session = False

    def _take_cookie(self, cookies: Mapping[str, Any]) -> None:
        morsel = cookies.get(SESSION_COOKIE)
        if morsel is None:
            return
        expired = str(morsel["max-age"]) == "0"
        self.session_token = None if expired or not morsel.value else morsel.value

    async def send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = UNSET,
        data: bytes | str | None = None,
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        """One request, the answer as it came (no status check)."""
        hdrs = {**UI_HEADERS, **self.auth_headers(), **(headers or {})}
        body: bytes | str | None = data
        if json is not UNSET:
            body = jsonlib.dumps(json, separators=(",", ":"))
            hdrs["Content-Type"] = "application/json"
        elif data is not None:
            hdrs["Content-Type"] = content_type or "application/octet-stream"
        query = (
            {k: _query_value(v) for k, v in params.items() if v is not None}
            if params
            else None
        )
        try:
            async with self.client_session().request(
                method,
                self.base_url + path,
                params=query,
                data=body,
                headers=hdrs,
                timeout=self.timeout,
            ) as resp:
                raw = RawResponse(resp.status, resp.headers.copy(), await resp.read())
                self._take_cookie(resp.cookies)
                return raw
        except (ClientError, TimeoutError) as err:
            raise SmlightConnectionError(f"{method} {path}: connection failed") from err

    async def request(
        self,
        method: str,
        path: str,
        *,
        reauth: bool = True,
        **kwargs: Any,
    ) -> RawResponse:
        """A request whose refusal raises :class:`SmlightApiError`; signs in again once
        when the session ended (expired, pushed out by newer sign-ins, a restart)."""
        resp = await self.send(method, path, **kwargs)
        if (
            resp.status == 401
            and reauth
            and self._credentials is not None
            and api_error(resp).code == "auth_required"
        ):
            await self.login(*self._credentials)
            resp = await self.send(method, path, **kwargs)
        if resp.status >= 400:
            raise api_error(resp)
        return resp

    async def json(self, method: str, path: str, **kwargs: Any) -> Any:
        """A request with a JSON answer (``None`` for an empty one, 204)."""
        resp = await self.request(method, path, **kwargs)
        return resp.json() if resp.body else None

    async def text(self, method: str, path: str, **kwargs: Any) -> str:
        return (await self.request(method, path, **kwargs)).text

    async def _login_once(self, user: str, password: str) -> None:
        challenge = await self.json("GET", "/api/v3/auth/challenge", reauth=False)
        if not isinstance(challenge, dict) or not all(
            isinstance(challenge.get(k), str) for k in ("realm", "nonce", "qop")
        ):
            raise SmlightConnectionError("Unexpected sign-in challenge")
        nc = "00000001"
        cnonce = secrets.token_hex(8)
        body = {
            "user": user,
            "nonce": challenge["nonce"],
            "cnonce": cnonce,
            "nc": nc,
            "response": digest_response(
                user,
                password,
                realm=challenge["realm"],
                nonce=challenge["nonce"],
                nc=nc,
                cnonce=cnonce,
                qop=challenge["qop"],
            ),
        }
        await self.json("POST", LOGIN_PATH, json=body, reauth=False)

    async def login(self, user: str, password: str) -> None:
        """Sign in as the web UI does. A nonce used up meanwhile (``stale_nonce``: another
        client's sign-in from this address replaced it) gets one more challenge."""
        try:
            await self._login_once(user, password)
        except SmlightApiAuthError as err:
            if err.code != "stale_nonce":
                raise
            await self._login_once(user, password)
        self.own_session = True

    async def logout(self) -> None:
        """End the session (the device closes its WebSockets)."""
        await self.json("POST", "/api/v3/auth/logout", reauth=False)
        self.session_token = None
        self.own_session = False
