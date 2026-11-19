"""A fake SLZB-OS device for the API v3 tests.

An aiohttp server on 127.0.0.1 (the network boundary of the client) that speaks the firmware's
protocol: routes answer what a test set (a JSON error object otherwise, as the device does), every
request is recorded, the sign-in checks the Digest response the way ``web_auth.cpp`` does and
sets the session cookie, the WebSocket ``/api/v3/ws`` greets with ``hello``, answers pings and
records what the client sends; a test pushes messages and may replace the whole handler.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import hashlib
import json
import secrets
from typing import Any

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

JsonObject = dict[str, Any]
WsHandler = Callable[[web.WebSocketResponse, web.Request], Awaitable[None]]


@dataclass
class Seen:
    method: str
    path: str  # percent-encoded, as it went over the wire
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Answer:
    status: int = 200
    json: Any = None
    body: bytes | None = None
    headers: dict[str, str] | None = None
    content_type: str | None = None
    delay: float = 0.0  # a slow device: the answer leaves after this many seconds


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


class FakeDevice:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Answer | list[Answer]] = {}
        self.default: Answer | None = None
        self.seen: list[Seen] = []
        # web auth: off unless a password is set
        self.user = "admin"
        self.password: str | None = None
        self.realm = "slzb"
        self.nonces: set[str] = set()
        self.stale_logins = 0  # sign-ins answered stale_nonce before one is checked
        self.sessions: set[str] = set()
        # the WebSocket
        self.ws_handler: WsHandler = self.standard_ws
        self.ws_hello_max = 1
        self.ws_refuse: list[str] = []  # error codes of the next handshakes, one each
        self.ws_inbox: asyncio.Queue[JsonObject] = asyncio.Queue()
        self.ws_handshakes: list[dict[str, str]] = []
        self.ws_answer_pings = True
        self.ws: web.WebSocketResponse | None = None
        self.ws_open = asyncio.Event()
        app = web.Application()
        app.router.add_get("/api/v3/ws", self._ws)
        app.router.add_route("*", "/{tail:.*}", self._http)
        self.server = TestServer(app, host="127.0.0.1")

    async def start(self) -> FakeDevice:
        await self.server.start_server()
        return self

    async def close(self) -> None:
        await self.server.close()

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.server.port}"

    # ---- HTTP ----

    def answer(
        self,
        method: str,
        path: str,
        *answers: Answer,
        status: int = 200,
        json: Any = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        content_type: str | None = None,
    ) -> None:
        """What ``method path`` answers; several answers: one per request, the last one stays."""
        if answers:
            self.routes[(method, path)] = list(answers)
        else:
            self.routes[(method, path)] = Answer(
                status, json, body, headers, content_type
            )

    def error(
        self, method: str, path: str, status: int, code: str, **extra: Any
    ) -> None:
        self.answer(
            method, path, status=status, json={"error": {"code": code, **extra}}
        )

    def requests(
        self, method: str | None = None, path: str | None = None
    ) -> list[Seen]:
        return [
            s
            for s in self.seen
            if (method is None or s.method == method)
            and (path is None or s.path == path)
        ]

    def _signed_in(self, request: web.Request) -> bool:
        return (
            self.password is None or request.cookies.get("SLZB_SID3") in self.sessions
        )

    def _auth_route(self, request: web.Request, seen: Seen) -> web.Response | None:
        path = seen.path
        if path == "/api/v3/auth":
            signed = self.password is not None and self._signed_in(request)
            state: JsonObject = {
                "enabled": self.password is not None,
                "signedIn": signed,
            }
            if signed:
                state["user"] = self.user
            return web.json_response(state)
        if path == "/api/v3/auth/challenge":
            nonce = secrets.token_hex(16)
            self.nonces.add(nonce)
            return web.json_response(
                {"realm": self.realm, "qop": "auth", "nonce": nonce, "opaque": "0" * 32}
            )
        if path == "/api/v3/auth/login":
            if self.password is None:
                return web.json_response({"ok": True})
            body = seen.json
            if self.stale_logins:
                self.stale_logins -= 1
                return self._err(401, "stale_nonce")
            if body.get("nonce") not in self.nonces:
                return self._err(401, "stale_nonce")
            self.nonces.discard(body["nonce"])
            ha1 = md5(f"{self.user}:{self.realm}:{self.password}")
            ha2 = md5("POST:/api/v3/auth/login")
            expected = md5(
                f"{ha1}:{body['nonce']}:{body['nc']}:{body['cnonce']}:auth:{ha2}"
            )
            if body.get("user") != self.user or body.get("response") != expected:
                return self._err(401, "wrong_credentials")
            token = secrets.token_hex(16)
            self.sessions.add(token)
            resp = web.json_response({"ok": True})
            resp.headers["Set-Cookie"] = (
                f"SLZB_SID3={token}; Path=/; Max-Age=604800; HttpOnly; SameSite=Strict"
            )
            return resp
        if path == "/api/v3/auth/logout":
            self.sessions.discard(request.cookies.get("SLZB_SID3", ""))
            resp = web.json_response({"ok": True})
            resp.headers["Set-Cookie"] = (
                "SLZB_SID3=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"
            )
            return resp
        return None

    @staticmethod
    def _err(status: int, code: str) -> web.Response:
        return web.json_response({"error": {"code": code}}, status=status)

    async def _http(self, request: web.Request) -> web.StreamResponse:
        seen = Seen(
            request.method,
            request.rel_url.raw_path,
            dict(request.query),
            dict(request.headers),
            await request.read(),
        )
        self.seen.append(seen)
        key = (request.method, seen.path)
        configured = self.routes.get(key)
        if configured is None and key[1].startswith("/api/v3/auth"):
            auth = self._auth_route(request, seen)
            if auth is not None:
                return auth
        if not self._signed_in(request) and not key[1].startswith("/api/v3/auth"):
            return self._err(401, "auth_required")
        answer: Answer | None
        if isinstance(configured, list):
            answer = configured.pop(0) if len(configured) > 1 else configured[0]
        else:
            answer = configured or self.default
        if answer is None:
            return self._err(404, "not_found")
        if answer.delay:
            await asyncio.sleep(answer.delay)
        if answer.body is not None:
            return web.Response(
                status=answer.status,
                body=answer.body,
                headers=answer.headers,
                content_type=answer.content_type or "application/octet-stream",
            )
        if answer.json is None:
            return web.Response(status=answer.status, headers=answer.headers)
        return web.json_response(
            answer.json, status=answer.status, headers=answer.headers
        )

    # ---- WebSocket ----

    async def push(self, message: Any) -> None:
        assert self.ws is not None, "no WebSocket open"
        await self.ws.send_str(json.dumps(message))

    async def next_message(self, timeout: float = 3.0) -> JsonObject:
        """The next message the client sent (subscriptions, pings)."""
        async with asyncio.timeout(timeout):
            return await self.ws_inbox.get()

    async def standard_ws(
        self, ws: web.WebSocketResponse, request: web.Request
    ) -> None:
        if self.ws_refuse:
            await ws.send_str(json.dumps({"t": "error", "code": self.ws_refuse.pop(0)}))
            return
        if not self._signed_in(request):
            await ws.send_str(json.dumps({"t": "error", "code": "auth_required"}))
            return
        await ws.send_str(json.dumps({"t": "hello", "max": self.ws_hello_max}))
        self.ws = ws
        self.ws_open.set()
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            await self.ws_inbox.put(data)
            if data.get("op") == "ping" and self.ws_answer_pings:
                await ws.send_str('{"t":"pong"}')

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        self.ws_handshakes.append(dict(request.headers))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        try:
            await self.ws_handler(ws, request)
        finally:
            if self.ws is ws:
                self.ws = None
                self.ws_open.clear()
            await ws.close()
        return ws
