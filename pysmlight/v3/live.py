"""The live link of API v3: the WebSocket ``/api/v3/ws``.

The device pushes a resource whenever it changes, whoever changed it, only to the clients that
subscribed to it: ``{"t": "res", "r": "<resource>", "o": "<origin>", "d": {...}}``, where ``d``
holds only what changed (merged into the state: objects key by key, anything else replaced).
``{"t": "resync"}`` says messages were dropped: fetch again. The client pings every 25 s and
reconnects when the pong is missing for 8 s; after every reconnect the tracked resources are
fetched again, so nothing missed while offline stays stale.

A client without ``Origin`` (this one) has a slot of its own on ESP32-S3 models
(``system.web.apiMax``); on the classic ESP32 it takes one of the browser windows' slots.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
import contextlib
import json
import logging
from typing import Any

from aiohttp import ClientWebSocketResponse, WSMsgType
from aiohttp.client_exceptions import ClientError

from ..const import Pages, Settings
from ..exceptions import SmlightApiAuthError, SmlightError
from ..models import SettingsEvent
from .compat import SETTINGS_PAGES, settings_events, v2_changes
from .transport import JsonObject, Transport

_LOGGER = logging.getLogger(__name__)

PING_INTERVAL = 25.0
PONG_TIMEOUT = 8.0
CONNECT_TIMEOUT = 10.0
BACKOFF_MIN = 1.0
BACKOFF_MAX = 15.0

# event streams: pushed, never fetched (no GET /api/v3/<name>)
EVENT_STREAMS = frozenset(
    {"log", "wifiscan", "zhbvalues", "zhbevents", "scriptui", "appevents"}
)
# refusals of the handshake that a retry may get past (a window closed, the gate opened)
RETRY_CODES = frozenset({"too_many_sessions", "web_disabled"})

ResourceCallback = Callable[[JsonObject, str | None], None]


def merge(base: Any, patch: Any) -> Any:
    """A pushed change merged into a state, as the web UI does (``store.ts``)."""
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return patch
    out = dict(base)
    for key, value in patch.items():
        out[key] = merge(base.get(key), value)
    return out


class LiveRefused(SmlightError):
    """The device refused the WebSocket: ``code`` as its message said."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"WebSocket refused: {code}")


def _call(cb: Callable[..., None], *args: Any) -> None:
    # a listener's error must not end the link of every other listener
    try:
        cb(*args)
    except Exception:
        _LOGGER.exception("Error in a live callback")


class LiveClient:
    """Subscriptions, tracked states and the WebSocket's life (reconnects, heartbeat)."""

    def __init__(
        self,
        transport: Transport,
        *,
        ping_interval: float = PING_INTERVAL,
        pong_timeout: float = PONG_TIMEOUT,
        backoff_min: float = BACKOFF_MIN,
        backoff_max: float = BACKOFF_MAX,
    ) -> None:
        self._t = transport
        self.ping_interval = ping_interval
        self.pong_timeout = pong_timeout
        self.backoff_min = backoff_min
        self.backoff_max = backoff_max
        self._listeners: dict[str, list[ResourceCallback]] = {}
        self._tracked: dict[str, int] = {}
        self._states: dict[str, JsonObject] = {}
        self._errors: dict[str, Exception] = {}
        self._settings_cb: dict[Settings, Callable[[SettingsEvent], None]] = {}
        self._page_cb: dict[Pages, Callable[[dict[str, Any]], None]] = {}
        self._compat_tracks: dict[str, Callable[[], None]] = {}
        self._connection_cb: list[Callable[[bool], None]] = []
        self._resync_cb: list[Callable[[], None]] = []
        self._ws: ClientWebSocketResponse | None = None
        self._task: asyncio.Task[None] | None = None
        self._jobs: set[asyncio.Task[Any]] = set()
        self._pong = asyncio.Event()
        self._connected = asyncio.Event()
        self._running = False
        self.max_sessions: int | None = None
        self.last_refusal: str | None = None
        self.error: BaseException | None = None

    # ---- state ----

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def state(self, name: str) -> JsonObject | None:
        """The merged state of a tracked resource (``None`` before it was fetched)."""
        return self._states.get(name)

    def fetch_error(self, name: str) -> Exception | None:
        """Why the last fetch of a tracked resource failed (404: the model lacks it)."""
        return self._errors.get(name)

    def names(self) -> set[str]:
        """Every resource the client subscribes to."""
        return set(self._listeners) | set(self._tracked)

    # ---- listeners ----

    def subscribe(self, name: str, callback: ResourceCallback) -> Callable[[], None]:
        """Call ``callback(data, origin)`` for every push of a resource or event stream; ``data``
        is what the device sent (only what changed). Returns the function that removes it."""
        first = name not in self.names()
        self._listeners.setdefault(name, []).append(callback)
        if first:
            self._spawn(self._send_op("sub", [name]))

        def remove() -> None:
            callbacks = self._listeners.get(name, [])
            if callback in callbacks:
                callbacks.remove(callback)
            if not callbacks:
                self._listeners.pop(name, None)
            self._dropped(name)

        return remove

    def track(self, name: str) -> Callable[[], None]:
        """Keep the state of a resource: fetched on every (re)connect and resync, pushes merged
        into it (:meth:`state`). Returns the function that stops it."""
        if name in EVENT_STREAMS:
            raise ValueError(f"{name} is an event stream: subscribe() to it")
        first = name not in self.names()
        users = self._tracked.get(name, 0)
        self._tracked[name] = users + 1
        if first:
            self._spawn(self._send_op("sub", [name]))
        if not users and self.connected:
            self._spawn(self._fetch(name))
        stopped = False

        def remove() -> None:
            nonlocal stopped
            if stopped:
                return
            stopped = True
            left = self._tracked[name] - 1
            if left:
                self._tracked[name] = left
            else:
                del self._tracked[name]
                self._states.pop(name, None)
                self._errors.pop(name, None)
            self._dropped(name)

        return remove

    def on_connection(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """``callback(True)`` when the link is up (after its hello), ``callback(False)`` when lost."""
        self._connection_cb.append(callback)
        return lambda: self._remove(self._connection_cb, callback)

    def on_resync(self, callback: Callable[[], None]) -> Callable[[], None]:
        """``callback()`` after a reconnect and a resync, once the tracked states were fetched:
        anything else the caller keeps of a pushed resource may be stale."""
        self._resync_cb.append(callback)
        return lambda: self._remove(self._resync_cb, callback)

    @staticmethod
    def _remove(callbacks: list[Any], callback: Any) -> None:
        if callback in callbacks:
            callbacks.remove(callback)

    def _dropped(self, name: str) -> None:
        if name not in self.names():
            self._spawn(self._send_op("unsub", [name]))

    # ---- the settings events of API v2 (SAVE_PARAMS of sseClient) ----

    def _compat_track(self, page: Pages) -> None:
        for name, p in SETTINGS_PAGES.items():
            if p == page and name not in self._compat_tracks:
                self._compat_tracks[name] = self.track(name)

    def _compat_untrack(self, page: Pages) -> None:
        if any(s.value[0] == page for s in self._settings_cb) or page in self._page_cb:
            return
        for name, p in SETTINGS_PAGES.items():
            if p == page and name in self._compat_tracks:
                self._compat_tracks.pop(name)()

    def register_settings_cb(
        self, setting: Settings, cb: Callable[[SettingsEvent], None]
    ) -> Callable[[], None]:
        """As :meth:`pysmlight.sse.sseClient.register_settings_cb`: ``cb(SettingsEvent)`` when the
        setting changed, made of the v3 resource's pushes."""
        self._settings_cb[setting] = cb
        self._compat_track(setting.value[0])

        def remove() -> None:
            if self._settings_cb.get(setting) is cb:
                del self._settings_cb[setting]
                self._compat_untrack(setting.value[0])

        return remove

    def register_page_cb(
        self, page: Pages, cb: Callable[[dict[str, Any]], None]
    ) -> Callable[[], None]:
        """As :meth:`pysmlight.sse.sseClient.register_page_cb`: ``cb(changes)`` in the keys of
        API v2 (pages 5 VPN, 7 updates, 8 LEDs, 21 Ambilight, 32 BLE)."""
        if page not in SETTINGS_PAGES.values():
            raise ValueError(f"No v3 resource for page {page!r}")
        self._page_cb[page] = cb
        self._compat_track(page)

        def remove() -> None:
            if self._page_cb.get(page) is cb:
                del self._page_cb[page]
                self._compat_untrack(page)

        return remove

    def _compat_changes(
        self,
        name: str,
        before: JsonObject | None,
        after: JsonObject,
        origin: str | None,
    ) -> None:
        page = SETTINGS_PAGES.get(name)
        if page is None:
            return
        changes = v2_changes(name, before, after)
        if not changes:
            return
        if page_cb := self._page_cb.get(page):
            _call(page_cb, changes)
        for setting, event in settings_events(page, changes, origin):
            if cb := self._settings_cb.get(setting):
                _call(cb, event)

    # ---- the link ----

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        """A job for the open link (a subscription, a fetch); dropped while offline: the next
        hello sends every subscription and fetches every tracked state."""
        if not self.connected:
            coro.close()
            return
        task = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(task)
        task.add_done_callback(self._job_done)

    def _job_done(self, task: asyncio.Task[Any]) -> None:
        self._jobs.discard(task)
        if not task.cancelled() and (err := task.exception()) is not None:
            _LOGGER.debug("Live job failed: %s", err)

    async def _send(self, message: Mapping[str, Any]) -> None:
        ws = self._ws
        if ws is not None and not ws.closed:
            await ws.send_str(json.dumps(message, separators=(",", ":")))

    async def _send_op(self, op: str, names: list[str]) -> None:
        await self._send({"op": op, "r": names})

    async def _fetch(self, name: str) -> None:
        before = self._states.get(name)
        try:
            data = await self._t.json("GET", f"/api/v3/{name}")
        except SmlightError as err:
            self._errors[name] = err
            _LOGGER.debug("Fetch of %s failed: %s", name, err)
            return
        if name not in self._tracked:  # stopped meanwhile
            return
        self._errors.pop(name, None)
        state = data if isinstance(data, dict) else {}
        self._states[name] = state
        self._compat_changes(name, before, state, None)

    async def _refetch(self) -> None:
        for name in list(self._tracked):
            await self._fetch(name)
        for cb in list(self._resync_cb):
            _call(cb)

    def _set_connected(self, up: bool) -> None:
        if up == self.connected:
            return
        if up:
            self._connected.set()
        else:
            self._connected.clear()
        for cb in list(self._connection_cb):
            _call(cb, up)

    async def wait_connected(self, timeout: float | None = None) -> None:
        """Until the link is up (``TimeoutError`` after ``timeout`` s)."""
        async with asyncio.timeout(timeout):
            await self._connected.wait()

    def _handle(self, msg: JsonObject) -> bool:
        """One message of the open link; ``True``: fetch every tracked state again."""
        kind = msg.get("t")
        if kind == "pong":
            self._pong.set()
        elif kind == "resync":
            return True
        elif kind == "res" and isinstance(msg.get("r"), str):
            name: str = msg["r"]
            data = msg.get("d")
            data = data if isinstance(data, dict) else {}
            origin = msg.get("o") if isinstance(msg.get("o"), str) else None
            if name in self._tracked:
                before = self._states.get(name)
                after = merge(before, data) if before is not None else None
                if after is not None:
                    self._states[name] = after
                    self._compat_changes(name, before, after, origin)
            for cb in list(self._listeners.get(name, [])):
                _call(cb, data, origin)
        return False

    async def _pong_in_time(self) -> bool:
        """One ping after the interval; whether its pong came in time."""
        await asyncio.sleep(self.ping_interval)
        self._pong.clear()
        await self._send({"op": "ping"})
        try:
            async with asyncio.timeout(self.pong_timeout):
                await self._pong.wait()
        except TimeoutError:
            return False
        return True

    async def _heartbeat(self, ws: ClientWebSocketResponse) -> None:
        """Pings while the link is up; a pong missing closes it, which ends the reader (and the
        link is made again). Cancelled when the link ended otherwise."""
        while await self._pong_in_time():
            pass
        _LOGGER.debug("No pong within %.0f s: reconnecting", self.pong_timeout)
        await ws.close()

    async def _hello(self, ws: ClientWebSocketResponse) -> None:
        """The first message: ``hello``, or the refusal (then the device closes)."""
        async with asyncio.timeout(CONNECT_TIMEOUT):
            msg = await ws.receive()
        if msg.type != WSMsgType.TEXT:
            raise ConnectionError(f"WebSocket closed before its hello ({msg.type!r})")
        first = json.loads(msg.data)
        if first.get("t") == "error":
            raise LiveRefused(str(first.get("code")))
        if first.get("t") != "hello":
            raise ConnectionError(f"Unexpected first message: {first!r}")
        self.max_sessions = first.get("max")
        self.last_refusal = None

    async def _session(self) -> None:
        """One connection, from the handshake until it is lost."""
        session = self._t.client_session()
        async with asyncio.timeout(CONNECT_TIMEOUT):
            ws = await session.ws_connect(
                self._t.ws_url, headers=self._t.auth_headers()
            )
        self._ws = ws
        heartbeat: asyncio.Task[None] | None = None
        try:
            await self._hello(ws)
            if self.names():
                await self._send_op("sub", sorted(self.names()))
            self._set_connected(True)
            heartbeat = asyncio.get_running_loop().create_task(self._heartbeat(ws))
            await self._refetch()
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    _LOGGER.debug("Not JSON: %r", msg.data)
                    continue
                if isinstance(data, dict) and self._handle(data):
                    await self._refetch()
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat
            for job in list(self._jobs):
                job.cancel()
            self._ws = None
            await ws.close()
            self._set_connected(False)

    async def run(self) -> None:
        """Keep the link up until :meth:`stop` (reconnects with a backoff of 1 to 15 s).

        Raises :class:`SmlightApiAuthError` when the device wants a sign-in and the client has no
        credentials, :class:`LiveRefused` for a refusal no retry gets past."""
        self._running = True
        backoff = self.backoff_min
        signed_in_again = False
        while self._running:
            try:
                await self._session()
                backoff = self.backoff_min
                signed_in_again = False
                continue
            except LiveRefused as err:
                self.last_refusal = err.code
                if err.code == "auth_required":
                    credentials = self._t.credentials
                    if credentials is None or signed_in_again:
                        raise SmlightApiAuthError(401, "auth_required") from err
                    await self._t.login(*credentials)
                    signed_in_again = True
                    continue
                if err.code not in RETRY_CODES:
                    raise
                _LOGGER.debug(
                    "WebSocket refused (%s), retrying in %.0f s", err.code, backoff
                )
            except (ClientError, ConnectionError, TimeoutError, ValueError) as err:
                _LOGGER.debug("WebSocket lost (%s), retrying in %.0f s", err, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.backoff_max)

    async def start(self) -> None:
        """Run the link in a task of its own; what ended it is kept in :attr:`error`."""
        if self._task is None or self._task.done():
            self.error = None
            self._task = asyncio.get_running_loop().create_task(self.run())
            self._task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (err := task.exception()) is not None:
            self.error = err
            _LOGGER.error("Live link of %s ended: %s", self._t.host, err)

    async def stop(self) -> None:
        """Close the link and end :meth:`run`."""
        self._running = False
        if self._ws is not None:
            await self._ws.close()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def __aenter__(self) -> LiveClient:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()
