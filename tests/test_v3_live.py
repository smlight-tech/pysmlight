"""The live link of API v3 (WebSocket ``/api/v3/ws``) against the fake device."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
from typing import Any

from aiohttp import web
import pytest

from pysmlight import Api3
from pysmlight.const import Pages, Settings
from pysmlight.exceptions import SmlightApiAuthError, SmlightApiError
from pysmlight.models import SettingsEvent
from pysmlight.v3 import LiveClient, LiveRefused, merge

from . import load_fixture
from .v3_device import Answer, FakeDevice


def fx(resource: str) -> dict[str, Any]:
    return json.loads(load_fixture(f"v3/ultima3-{resource}.json"))


async def until(pred: Callable[[], bool], timeout: float = 3.0) -> None:
    """Until ``pred()`` holds; a deadline instead of a fixed wait."""
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.005)


def state_of(live: LiveClient, name: str) -> dict[str, Any]:
    state = live.state(name)
    assert state is not None, f"{name} not fetched"
    return state


def live_of(fake: FakeDevice, **kwargs: Any) -> tuple[Api3, LiveClient]:
    api = Api3(fake.host)
    api.live = LiveClient(api.transport, backoff_min=0.01, backoff_max=0.05, **kwargs)
    return api, api.live


@pytest.fixture
async def link(fake: FakeDevice):
    api, live = live_of(fake)
    yield live
    await api.close()


def test_merge() -> None:
    base = {"a": 1, "b": {"c": 2, "d": [1, 2]}, "e": {"f": 1}}
    assert merge(base, {"b": {"c": 3, "d": [9]}, "e": None, "g": 0}) == {
        "a": 1,
        "b": {"c": 3, "d": [9]},  # a list is replaced
        "e": None,  # null stays a value (pendingName, time.now)
        "g": 0,
    }
    assert base["b"] == {"c": 2, "d": [1, 2]}  # the base is not changed
    assert merge(None, {"x": 1}) == {"x": 1}
    assert merge({"x": 1}, [1]) == [1]


async def test_hello_and_subscriptions(fake: FakeDevice, link: LiveClient) -> None:
    got: list[tuple[dict[str, Any], str | None]] = []
    link.subscribe("system", lambda d, o: got.append((d, o)))
    link.subscribe("log", lambda d, o: got.append((d, o)))
    states: list[bool] = []
    link.on_connection(states.append)
    await link.start()
    await link.wait_connected(3)
    assert states == [True]
    assert link.max_sessions == 1
    assert await fake.next_message() == {"op": "sub", "r": ["log", "system"]}
    # no Origin: the device puts the client in an API slot
    assert "Origin" not in fake.ws_handshakes[0]
    await fake.push({"t": "res", "r": "system", "o": "device", "d": {"temp": 43.0}})
    await fake.push(
        {"t": "res", "r": "log", "d": {"line": "[19.11.2026 10:00:00] WEB3 | x"}}
    )
    await until(lambda: len(got) == 2)
    assert got == [
        ({"temp": 43.0}, "device"),
        ({"line": "[19.11.2026 10:00:00] WEB3 | x"}, None),
    ]


async def test_subscribe_while_connected_and_remove(
    fake: FakeDevice, link: LiveClient
) -> None:
    await link.start()
    await link.wait_connected(3)
    first = link.subscribe("ota", lambda d, o: None)
    second = link.subscribe("ota", lambda d, o: None)
    assert await fake.next_message() == {"op": "sub", "r": ["ota"]}
    first()
    first()  # twice: nothing more
    second()
    assert await fake.next_message() == {"op": "unsub", "r": ["ota"]}
    assert link.names() == set()


async def test_track_fetches_and_merges(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/leds", json=fx("leds"))
    stop = link.track("leds")
    assert link.state("leds") is None
    await link.start()
    await link.wait_connected(3)
    await until(lambda: link.state("leds") is not None)
    assert link.state("leds") == fx("leds")
    await fake.push(
        {"t": "res", "r": "leds", "o": "ui", "d": {"nightMode": {"enabled": True}}}
    )
    await until(lambda: state_of(link, "leds")["nightMode"]["enabled"] is True)
    assert state_of(link, "leds")["nightMode"] == {
        "enabled": True,
        "start": 22,
        "end": 7,
    }
    assert await fake.next_message() == {"op": "sub", "r": ["leds"]}
    stop()
    stop()
    assert await fake.next_message() == {"op": "unsub", "r": ["leds"]}
    assert link.state("leds") is None


async def test_track_while_connected(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer(
        "GET", "/api/v3/ota", json={"state": "idle", "source": "", "percent": 0}
    )
    await link.start()
    await link.wait_connected(3)
    other = link.track("ota")
    again = link.track("ota")  # a second user: no second fetch
    await until(lambda: link.state("ota") is not None)
    assert len(fake.requests("GET", "/api/v3/ota")) == 1
    other()
    assert link.state("ota") is not None  # still tracked by the other user
    again()
    assert link.state("ota") is None


def test_track_event_stream(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    with pytest.raises(ValueError):
        live.track("zhbevents")


async def test_fetch_error_and_push_without_state(
    fake: FakeDevice, link: LiveClient
) -> None:
    link.track("rf")  # 404: the model has no RF add-on
    got: list[dict[str, Any]] = []
    link.subscribe("rf", lambda d, o: got.append(d))
    await link.start()
    await link.wait_connected(3)
    await until(lambda: link.fetch_error("rf") is not None)
    err = link.fetch_error("rf")
    assert isinstance(err, SmlightApiError) and err.status == 404
    await fake.push({"t": "res", "r": "rf", "d": {"status": "idle"}})
    await until(lambda: bool(got))
    assert link.state("rf") is None  # a part is no state


async def test_stopped_while_fetching(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/time", Answer(json={"now": 1}, delay=0.2))
    await link.start()
    await link.wait_connected(3)
    stop = link.track("time")
    await until(lambda: bool(fake.requests("GET", "/api/v3/time")))
    stop()
    await until(lambda: not link._jobs)
    assert link.state("time") is None


async def test_resync_fetches_again(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/system", json=fx("system"))
    link.track("system")
    resyncs: list[int] = []
    link.on_resync(lambda: resyncs.append(len(fake.requests("GET", "/api/v3/system"))))
    await link.start()
    await link.wait_connected(3)
    await until(lambda: resyncs == [1])
    await fake.push({"t": "resync"})
    await until(lambda: resyncs == [1, 2])


async def test_reconnect_after_the_device_closed(
    fake: FakeDevice, link: LiveClient
) -> None:
    fake.answer("GET", "/api/v3/system", json=fx("system"))
    link.track("system")
    states: list[bool] = []
    remove = link.on_connection(states.append)
    await link.start()
    await link.wait_connected(3)
    assert fake.ws is not None
    await fake.ws.close()  # the device restarted
    await until(lambda: states == [True, False, True])
    assert len(fake.ws_handshakes) == 2
    await until(lambda: len(fake.requests("GET", "/api/v3/system")) == 2)
    remove()
    remove()


async def test_heartbeat(fake: FakeDevice) -> None:
    api, live = live_of(fake, ping_interval=0.02, pong_timeout=0.05)
    try:
        await live.start()
        await live.wait_connected(3)
        assert await fake.next_message() == {"op": "ping"}
        assert await fake.next_message() == {"op": "ping"}  # pongs came: the link stays
        assert len(fake.ws_handshakes) == 1
        fake.ws_answer_pings = False  # a device that went away
        await until(lambda: len(fake.ws_handshakes) == 2)
    finally:
        await api.close()


async def test_refused_then_let_in(fake: FakeDevice, link: LiveClient) -> None:
    fake.ws_refuse = ["too_many_sessions", "web_disabled"]
    refusals: list[str | None] = []
    link.on_connection(lambda up: refusals.append(link.last_refusal))
    await link.start()
    await link.wait_connected(3)
    assert len(fake.ws_handshakes) == 3
    assert refusals == [None]


async def test_refusal_without_retry(fake: FakeDevice) -> None:
    fake.ws_refuse = ["origin_not_allowed"]
    _, live = live_of(fake)
    with pytest.raises(LiveRefused) as err:
        await live.run()
    assert err.value.code == "origin_not_allowed"
    assert live.last_refusal == "origin_not_allowed"


async def test_signs_in_for_the_websocket(fake: FakeDevice) -> None:
    fake.password = "secret"
    api = Api3(fake.host, user="admin", password="secret")
    api.live = LiveClient(api.transport, backoff_min=0.01)
    try:
        await api.live.start()
        await api.live.wait_connected(3)
        assert fake.ws_handshakes[-1]["Cookie"] == f"SLZB_SID3={api.session_token}"
    finally:
        await api.close()


async def test_auth_required_without_credentials(fake: FakeDevice) -> None:
    fake.password = "secret"
    _, live = live_of(fake)
    with pytest.raises(SmlightApiAuthError):
        await live.run()


async def test_auth_refused_again_after_sign_in(fake: FakeDevice) -> None:
    fake.ws_refuse = ["auth_required", "auth_required"]
    api, live = live_of(fake)
    api.transport.set_credentials("admin", "secret")
    with pytest.raises(SmlightApiAuthError):
        await live.run()
    assert len(fake.requests("POST", "/api/v3/auth/login")) == 1


async def test_start_keeps_the_error(fake: FakeDevice, link: LiveClient) -> None:
    fake.ws_refuse = ["origin_not_allowed"]
    await link.start()
    await until(lambda: link.error is not None)
    assert isinstance(link.error, LiveRefused)
    await link.stop()


async def test_bad_first_messages(fake: FakeDevice, link: LiveClient) -> None:
    calls = 0

    async def odd(ws: web.WebSocketResponse, request: web.Request) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            await ws.send_str('{"t":"welcome"}')
        elif calls == 2:
            await ws.send_bytes(b"\x00")
        elif calls == 3:
            await ws.send_str("not json")
        else:
            await fake.standard_ws(ws, request)

    fake.ws_handler = odd
    await link.start()
    await link.wait_connected(3)
    assert calls == 4


async def test_odd_messages_are_ignored(
    fake: FakeDevice, link: LiveClient, caplog: pytest.LogCaptureFixture
) -> None:
    got: list[dict[str, Any]] = []

    def broken(d: dict[str, Any], o: str | None) -> None:
        raise RuntimeError("listener bug")

    link.subscribe("ui", broken)
    link.subscribe("ui", lambda d, o: got.append(d))
    await link.start()
    await link.wait_connected(3)
    assert fake.ws is not None
    await fake.ws.send_bytes(b"\x01\x02")
    await fake.ws.send_str("{broken")
    await fake.push({"t": "res", "r": 5, "d": {}})
    await fake.push(["not", "an", "object"])
    await fake.push({"t": "res", "r": "ui", "d": "text", "o": 3})
    await fake.push({"t": "res", "r": "ui", "d": {"theme": "dark"}})
    with caplog.at_level(logging.ERROR):
        await until(lambda: len(got) == 2)
    assert got == [{}, {"theme": "dark"}]  # a "d" that is no object is an empty change
    assert "Error in a live callback" in caplog.text
    assert link.connected


async def test_v2_settings_callbacks(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/leds", json=fx("leds"))
    fake.answer("GET", "/api/v3/ambilight", json=fx("ambilight"))
    events: list[SettingsEvent] = []
    pages: list[dict[str, Any]] = []
    remove_led = link.register_settings_cb(Settings.DISABLE_LEDS, events.append)
    link.register_settings_cb(Settings.NIGHT_MODE, events.append)
    remove_page = link.register_page_cb(Pages.API2_PAGE_AMBILIGHT, pages.append)
    await link.start()
    await link.wait_connected(3)
    await until(
        lambda: link.state("leds") is not None and link.state("ambilight") is not None
    )
    assert events == [] and pages == []  # the first state is no change
    await fake.push({"t": "res", "r": "leds", "o": "mqtt", "d": {"disabled": True}})
    await fake.push(
        {
            "t": "res",
            "r": "ambilight",
            "o": "script",
            "d": {"effect": "fire", "brightness": 10},
        }
    )
    await fake.push(
        {"t": "res", "r": "ambilight", "o": "device", "d": {"effect": "warning"}}
    )  # a blink
    await until(lambda: bool(events) and len(pages) == 1)
    assert events == [
        SettingsEvent(
            page=8, origin="mqtt", needReboot=False, setting={"disableLeds": True}
        )
    ]
    assert pages == [{"ultLedMode": 7, "ultLedBri": 10}]
    remove_led()
    remove_led()
    assert "leds" in link.names()  # NIGHT_MODE still wants the LEDs
    remove_page()
    await until(lambda: "ambilight" not in link.names())


async def test_v2_changes_while_offline(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/updates", json=fx("updates"))
    events: list[SettingsEvent] = []
    link.register_settings_cb(Settings.ZB_AUTOUPDATE, events.append)
    await link.start()
    await link.wait_connected(3)
    await until(lambda: link.state("updates") is not None)
    changed = fx("updates")
    changed["autoRadio"]["enabled"] = True
    fake.answer("GET", "/api/v3/updates", json=changed)
    assert fake.ws is not None
    await fake.ws.close()
    await until(
        lambda: bool(events)
    )  # fetched again after the reconnect: the change is told
    assert events == [
        SettingsEvent(page=7, origin=None, needReboot=True, setting={"enabled": True})
    ]


def test_page_cb_of_a_page_without_resource(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    with pytest.raises(ValueError):
        live.register_page_cb(Pages.API2_PAGE_MQTT_API, lambda changes: None)


async def test_wait_connected_timeout(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    with pytest.raises(TimeoutError):
        await live.wait_connected(0.05)


async def test_offline_jobs_are_dropped(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    remove = live.subscribe("system", lambda d, o: None)
    remove()  # neither the sub nor the unsub is sent offline (a hello sends what is wanted then)
    assert live.names() == set()
    await live.stop()  # never started


async def test_a_failing_job_is_logged(
    fake: FakeDevice,
    link: LiveClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await link.start()
    await link.wait_connected(3)
    ws = link._ws
    assert ws is not None

    async def broken(data: str, compress: int | None = None) -> None:
        raise ConnectionResetError("socket gone")

    monkeypatch.setattr(ws, "send_str", broken)  # the socket fails under the client
    with caplog.at_level(logging.DEBUG, logger="pysmlight.v3.live"):
        link.subscribe("ota", lambda d, o: None)
        await until(lambda: "Live job failed" in caplog.text)


async def test_start_twice_and_context(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    async with live:
        await live.start()  # already running
        await live.wait_connected(3)
        assert len(fake.ws_handshakes) == 1
    assert not live.connected


async def test_lost_link_cancels_its_jobs(fake: FakeDevice, link: LiveClient) -> None:
    fake.answer("GET", "/api/v3/time", Answer(json={"now": 1}, delay=2.0))
    await link.start()
    await link.wait_connected(3)
    link.track("time")
    await until(lambda: bool(fake.requests("GET", "/api/v3/time")) and bool(link._jobs))
    assert fake.ws is not None
    await fake.ws.close()
    await until(lambda: not link._jobs)  # the fetch of the lost link is cancelled
    assert link.state("time") is None


async def test_stop_while_waiting_to_retry(fake: FakeDevice) -> None:
    fake.ws_refuse = ["too_many_sessions"] * 3
    api = Api3(fake.host)
    api.live = LiveClient(api.transport, backoff_min=30.0)
    await api.live.start()
    await until(lambda: api.live.last_refusal == "too_many_sessions")
    async with asyncio.timeout(2):  # not the 30 s of the backoff
        await api.close()
    assert api.live.error is None


async def test_replaced_callbacks(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    old_page = live.register_page_cb(Pages.API2_PAGE_BLE, lambda changes: None)
    live.register_page_cb(Pages.API2_PAGE_BLE, lambda changes: None)
    old_page()  # replaced meanwhile: the new one stays
    assert Pages.API2_PAGE_BLE in live._page_cb
    assert "ble" in live.names()
    old_setting = live.register_settings_cb(Settings.ENABLE_VPN, lambda event: None)
    live.register_settings_cb(Settings.ENABLE_VPN, lambda event: None)
    old_setting()
    assert Settings.ENABLE_VPN in live._settings_cb
    assert "vpn" in live.names()


async def test_send_while_offline(fake: FakeDevice) -> None:
    _, live = live_of(fake)
    await live._send({"op": "ping"})  # no link: nothing to send to
    assert fake.ws_handshakes == []
