"""Api3: the methods of Api2 on API v3, sign-in, close."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import ClientSession
import pytest

from pysmlight import Api3, detect_api_version
from pysmlight.const import Commands, Pages
from pysmlight.exceptions import (
    SmlightApiError,
    SmlightAuthError,
    SmlightConnectionError,
    SmlightError,
)
from pysmlight.models import AmbilightPayload, BuzzerPayload, Firmware, IRPayload

from . import load_fixture
from .v3_device import Answer, FakeDevice


def fx(model: str, resource: str) -> dict[str, Any]:
    return json.loads(load_fixture(f"v3/{model}-{resource}.json"))


def serve(fake: FakeDevice, model: str, *resources: str) -> None:
    for name in resources:
        fake.answer("GET", f"/api/v3/{name}", json=fx(model, name))


def paths(fake: FakeDevice) -> list[tuple[str, str]]:
    return [(s.method, s.path) for s in fake.seen]


@pytest.fixture
async def api(fake: FakeDevice):
    client = Api3(fake.host)
    yield client
    await client.close()


async def test_detect_api_version(fake: FakeDevice) -> None:
    async with ClientSession() as session:
        assert await detect_api_version(fake.host, session) == 2  # 404: API v2 only
        fake.answer("GET", "/api/v3/health", json={"ok": True})
        assert await detect_api_version(fake.host, session) == 2
        # an older firmware answering every path with its page
        fake.answer(
            "GET", "/api/v3/health", body=b"<html></html>", content_type="text/html"
        )
        assert await detect_api_version(fake.host, session) == 2
        fake.answer("GET", "/api/v3/health", json={"ok": True, "fw": "v3.4.5"})
        assert await detect_api_version(fake.host, session) == 3
    host = fake.host
    await fake.close()
    async with ClientSession() as session:
        with pytest.raises(SmlightConnectionError):  # no answer is no API version
            await detect_api_version(host, session)


async def test_get_info_ultima3(fake: FakeDevice, api: Api3) -> None:
    serve(fake, "ultima3", "system", "radios", "network", "updates", "ble", "addons")
    info = await api.get_info()
    assert info.model == "SLZB-Ultima3"
    assert len(info.radios) == 3
    assert [p for _, p in paths(fake)] == [
        "/api/v3/system",
        "/api/v3/radios",
        "/api/v3/network",
        "/api/v3/updates",
        "/api/v3/ble",
        "/api/v3/addons",
    ]
    assert api.u_device is True
    assert str(api.core_version) == "v3.4.5.dev0"
    answer = fake.routes[("GET", "/api/v3/system")]
    assert isinstance(answer, Answer)
    answer.json["fw"] = "v3.5.0"
    await api.get_info()
    assert str(api.core_version) == "v3.4.5.dev0"  # the version the client met first


async def test_get_info_slzb06(fake: FakeDevice, api: Api3) -> None:
    serve(fake, "slzb06", "system", "radios", "network", "updates")
    info = await api.get_info()
    assert info.model == "SLZB-06"
    assert len(fake.seen) == 4
    assert api.u_device is False


async def test_get_info_u2l_reads_lte(fake: FakeDevice, api: Api3) -> None:
    system = fx("ultima3", "system")
    system.update(model="SLZB-U2L")
    system["flags"].update(ult=False, mr=False)
    fake.answer("GET", "/api/v3/system", json=system)
    fake.answer("GET", "/api/v3/radios", json={"radios": []})
    serve(fake, "ultima3", "network", "updates", "ble")
    fake.answer("GET", "/api/v3/lte", json={**fx("ultima3", "lte"), "available": True})
    info = await api.get_info()
    assert info.addons == {"lte": True}
    assert ("GET", "/api/v3/lte") in paths(fake)


async def test_get_sensors(fake: FakeDevice, api: Api3) -> None:
    serve(
        fake,
        "ultima3",
        "system",
        "radios",
        "network",
        "leds",
        "updates",
        "vpn",
        "ble",
        "ambilight",
        "lte",
        "otbr",
    )
    sensors = await api.get_sensors()
    assert sensors.socket_uptime2 == 70
    assert sensors.ambilight is not None
    assert ("GET", "/api/v3/otbr") not in paths(fake)  # no radio runs the border router
    system = fx("ultima3", "system")
    system["flags"]["otbr"] = True
    fake.answer("GET", "/api/v3/system", json=system)
    assert (await api.get_sensors()).otbr_uptime == 3600


async def test_get_sensors_slzb06(fake: FakeDevice, api: Api3) -> None:
    serve(fake, "slzb06", "system", "radios", "network", "leds", "updates", "vpn")
    sensors = await api.get_sensors()
    assert sensors.ble is None
    assert len(fake.seen) == 6


@pytest.mark.parametrize(
    ("call", "path"),
    [
        (lambda a: a.cmds.reboot(), "/api/v3/system/reboot"),
        (lambda a: a.cmds.zb_restart(), "/api/v3/radios/1/restart"),
        (lambda a: a.cmds.zb_restart(idx=1), "/api/v3/radios/2/restart"),
        (lambda a: a.cmds.zb_bootloader(idx=2), "/api/v3/radios/3/bootloader"),
        (lambda a: a.cmds.zb_router(), "/api/v3/radios/1/rejoin"),
    ],
)
async def test_commands(fake: FakeDevice, api: Api3, call: Any, path: str) -> None:
    fake.default = Answer(json={"ok": True})
    await call(api)
    assert paths(fake) == [("POST", path)]


async def test_set_cmd(fake: FakeDevice, api: Api3) -> None:
    fake.default = Answer(json={"ok": True})
    assert await api.set_cmd(Commands.CMD_ESP_RES) is True
    with pytest.raises(ValueError):
        await api.set_cmd(Commands.CMD_ZB_RST, "radio:1")
    with pytest.raises(ValueError):
        await api.set_cmd(Commands.CMD_HARD_RESET)
    assert len(fake.seen) == 1


async def test_command_refused(fake: FakeDevice, api: Api3) -> None:
    fake.error("POST", "/api/v3/radios/1/rejoin", 409, "not_router")
    with pytest.raises(SmlightApiError) as err:
        await api.cmds.zb_router()
    assert err.value.code == "not_router"


async def test_fw_update_radio(fake: FakeDevice, api: Api3) -> None:
    serve(fake, "ultima3", "radios")
    fake.answer("POST", "/api/v3/radios/1/flash", json={"ok": True})
    fw = Firmware(
        mode="ZB",
        type=0,
        rev="20250212",
        link="https://u/ncp.gbl",
        prod=True,
        baud=115200,
    )
    assert await api.fw_update(fw) is True
    body = fake.requests("POST", "/api/v3/radios/1/flash")[0].json
    # radio 1 runs the Thread RCP: coordinator firmware makes it a coordinator
    assert body == {
        "url": "https://u/ncp.gbl",
        "mode": "coordinator",
        "channel": "release",
        "version": 20250212,
        "baud": 115200,
        "eraseNvm": True,
    }
    rcp = Firmware(
        mode="ZB",
        type=2,
        rev="20251218",
        link="https://u/rcp.gbl",
        prod=False,
        baud=460800,
    )
    fake.answer("POST", "/api/v3/radios/2/flash", json={"ok": True})
    await api.fw_update(rcp, idx=1, erase_nvm=False)
    body = fake.requests("POST", "/api/v3/radios/2/flash")[0].json
    assert (body["mode"], body["channel"], body["eraseNvm"]) == (
        "thread_rcp",
        "dev",
        False,
    )


async def test_fw_update_core(fake: FakeDevice, api: Api3) -> None:
    fake.answer("POST", "/api/v3/ota/url", json={"ok": True})
    fw = Firmware(mode="ESPs3", link="https://u/core.bin", ver="v3.4.6")
    assert await api.fw_update(fw) is True
    assert fake.seen[0].json == {"url": "https://u/core.bin"}
    with pytest.raises(ValueError):
        await api.fw_update(Firmware(mode="ESP"))


async def test_fw_update_refused(fake: FakeDevice, api: Api3) -> None:
    fake.error("POST", "/api/v3/ota/url", 409, "update_running")
    with pytest.raises(SmlightApiError) as err:
        await api.fw_update(Firmware(mode="ESP", link="https://u/core.bin"))
    assert err.value.code == "update_running"


@pytest.mark.parametrize(
    ("page", "toggle", "value", "path", "body"),
    [
        (
            Pages.API2_PAGE_SETTINGS_LED,
            "disableLeds",
            True,
            "/api/v3/leds",
            {"disabled": True},
        ),
        (
            Pages.API2_PAGE_SETTINGS_LED,
            "nightMode",
            False,
            "/api/v3/leds",
            {"nightMode": {"enabled": False}},
        ),
        (
            Pages.API2_PAGE_SETTINGS_OTA,
            "enabled",
            True,
            "/api/v3/updates",
            {"autoRadio": {"enabled": True}},
        ),
        (Pages.API2_PAGE_VPN, "enabled", True, "/api/v3/vpn", {"type": "wireguard"}),
        (Pages.API2_PAGE_BLE, "bleEn", False, "/api/v3/ble", {"enabled": False}),
        (Pages.API2_PAGE_BLE, "blePrxEn", True, "/api/v3/ble", {"proxy": True}),
    ],
)
async def test_set_toggle(
    fake: FakeDevice,
    api: Api3,
    page: Pages,
    toggle: str,
    value: bool,
    path: str,
    body: dict[str, Any],
) -> None:
    fake.answer("PATCH", path, json={"ok": True, "needReboot": False, "state": {}})
    assert await api.set_toggle(page, toggle, value) is True
    assert fake.seen[-1].method == "PATCH"
    assert fake.seen[-1].path == path
    assert fake.seen[-1].json == body


async def test_set_toggle_vpn_off(fake: FakeDevice, api: Api3) -> None:
    fake.answer("PATCH", "/api/v3/vpn", json={"ok": True})
    fake.answer(
        "GET", "/api/v3/vpn", json={**fx("ultima3", "vpn"), "type": "wireguard"}
    )
    await api.set_toggle(Pages.API2_PAGE_VPN, "enabled", False)
    assert fake.seen[-1].json == {"type": "off"}
    # off stops WireGuard only, as API v2 did: Tailscale stays
    fake.answer("GET", "/api/v3/vpn", json=fx("ultima3", "vpn"))
    await api.set_toggle(Pages.API2_PAGE_VPN, "enabled", False)
    assert fake.seen[-1].method == "GET"


async def test_set_toggle_unknown(api: Api3) -> None:
    with pytest.raises(ValueError):
        await api.set_toggle(Pages.API2_PAGE_SETTINGS_LED, "brightness", True)
    with pytest.raises(ValueError):
        await api.set_toggle(Pages.API2_PAGE_MQTT_API, "enabled", True)


async def test_set_ble_proxy(fake: FakeDevice, api: Api3) -> None:
    fake.answer(
        "PATCH", "/api/v3/ble", json={"ok": True, "needReboot": True, "state": {}}
    )
    fake.answer("POST", "/api/v3/system/reboot", json={"ok": True})
    assert await api.set_ble_proxy(True) is True
    assert fake.seen[0].json == {"enabled": True, "proxy": True}
    assert paths(fake)[-1] == ("POST", "/api/v3/system/reboot")
    fake.seen.clear()
    fake.answer(
        "PATCH", "/api/v3/ble", json={"ok": True, "needReboot": False, "state": {}}
    )
    await api.set_ble_proxy(False)
    assert paths(fake) == [("PATCH", "/api/v3/ble")]  # applied live: no restart


async def test_set_fw_channel(fake: FakeDevice, api: Api3) -> None:
    fake.answer("PATCH", "/api/v3/updates", json={"ok": True})
    await api.set_fw_channel("dev")
    await api.set_fw_channel(0)
    assert [s.json for s in fake.seen] == [{"channel": "dev"}, {"channel": "any"}]
    bad_values: tuple[Any, ...] = ("beta", 5, True)
    for bad in bad_values:
        with pytest.raises(ValueError):
            await api.set_fw_channel(bad)
    assert len(fake.seen) == 2


async def test_get_firmware_version(fake: FakeDevice, api: Api3) -> None:
    fake.answer(
        "GET",
        "/ota",
        json={
            "fw": [
                {
                    "ver": "v3.4.6",
                    "link": "https://u/core.bin",
                    "notes": "Fixes",
                    "dev": False,
                }
            ]
        },
    )
    api.catalog.base_url = f"http://{fake.host}/ota"
    api.u_device = True
    fw = await api.get_firmware_version("release")
    assert [f.ver for f in fw] == ["v3.4.6"]
    assert fw[0].mode == "ESPs3"
    assert fake.seen[0].query == {"type": "ESPs3"}


async def test_scan_wifi(fake: FakeDevice, api: Api3) -> None:
    with pytest.raises(SmlightError):
        await api.scan_wifi(lambda data: None)
    fake.answer("POST", "/api/v3/network/wifi/scan", json={"ok": True})
    results: list[dict[str, Any]] = []
    got = asyncio.Event()

    def on_result(data: dict[str, Any]) -> None:
        results.append(data)
        got.set()

    await api.live.start()
    await api.live.wait_connected(3)
    remove = await api.scan_wifi(on_result)
    assert await fake.next_message() == {"op": "sub", "r": ["wifiscan"]}
    networks = {
        "networks": [
            {"ssid": "Home", "rssi": -52, "channel": 6, "open": False, "auth": "WPA2"}
        ]
    }
    await fake.push({"t": "res", "r": "wifiscan", "d": networks})
    async with asyncio.timeout(3):
        await got.wait()
    assert results == [networks]
    remove()
    assert await fake.next_message() == {"op": "unsub", "r": ["wifiscan"]}


async def test_scan_wifi_refused(fake: FakeDevice, api: Api3) -> None:
    fake.error("POST", "/api/v3/network/wifi/scan", 409, "scan_running")
    await api.live.start()
    await api.live.wait_connected(3)
    with pytest.raises(SmlightApiError):
        await api.scan_wifi(lambda data: None)
    assert "wifiscan" not in api.live.names()


async def test_actions(fake: FakeDevice, api: Api3) -> None:
    fake.answer("PATCH", "/api/v3/ambilight", json={"ok": True})
    fake.answer("POST", "/api/v3/ir/send", json={"ok": True})
    fake.answer("POST", "/api/v3/audio/buzzer", json={"ok": True})
    serve(fake, "ultima3", "ir")
    assert (
        await api.actions.ambilight(AmbilightPayload(ultLedMode=7, ultLedBri=10))
        is True
    )
    assert fake.seen[-1].json == {"effect": "fire", "brightness": 10}
    raw = await api.actions.get_ir_code(IRPayload())
    assert raw == fx("ultima3", "ir")["last"]["raw"]
    assert await api.actions.send_ir_code(IRPayload(code="b4590c21", freq=38)) is True
    assert fake.seen[-1].json == {"raw": "b4590c21", "freq": 38}
    assert await api.actions.buzzer(BuzzerPayload(code="beep:d=4,o=5,b=100:c")) is True
    assert fake.seen[-1].json == {"rtttl": "beep:d=4,o=5,b=100:c"}
    with pytest.raises(ValueError):
        await api.actions.send_ir_code(IRPayload())
    with pytest.raises(ValueError):
        await api.actions.buzzer(BuzzerPayload())
    fake.answer("GET", "/api/v3/ir", json={"last": None})
    assert await api.actions.get_ir_code() is None


async def test_argument_checks(api: Api3) -> None:
    with pytest.raises(TypeError):
        await api.otbr.set_dataset()
    with pytest.raises(TypeError):
        await api.otbr.set_dataset(hex="0e08", dataset={"Channel": 15})
    with pytest.raises(TypeError):
        await api.zhb.group_command(1)
    with pytest.raises(TypeError):
        await api.zhb.group_command(1, on=True, level=3)
    with pytest.raises(TypeError):
        await api.audio.buzzer()
    with pytest.raises(TypeError):
        await api.audio.buzzer(preset=1, rtttl="x:d=4:c")


async def test_authenticate(fake: FakeDevice, api: Api3) -> None:
    assert await api.check_auth_needed() is False
    assert (
        await api.authenticate("admin", "x") is True
    )  # web auth off: nothing to sign in
    assert not fake.requests("POST", "/api/v3/auth/login")
    fake.password = "secret"
    assert await api.check_auth_needed() is True
    with pytest.raises(SmlightAuthError):
        await api.authenticate("admin", "wrong")
    assert await api.authenticate("admin", "secret") is True
    assert api.session_token in fake.sessions
    assert await api.check_auth_needed() is False


async def test_close_logs_out_its_own_session(fake: FakeDevice) -> None:
    fake.password = "secret"
    api = Api3(fake.host, user="admin", password="secret")
    await api.authenticate("admin", "secret")
    assert fake.sessions
    await api.close()
    assert not fake.sessions


async def test_close_keeps_the_session(fake: FakeDevice) -> None:
    fake.password = "secret"
    api = Api3(fake.host)
    await api.authenticate("admin", "secret")
    token = api.session_token
    await api.close(logout=False)
    assert token in fake.sessions
    again = Api3(fake.host, session_token=token)
    fake.answer("GET", "/api/v3/system", json={"model": "SLZB-06"})
    assert (await again.system.get())["model"] == "SLZB-06"
    await again.close()
    assert token in fake.sessions  # a session given to the client is not its own


async def test_close_with_the_device_gone(fake: FakeDevice) -> None:
    fake.password = "secret"
    api = Api3(fake.host)
    await api.authenticate("admin", "secret")
    await fake.close()
    await api.close()  # the logout fails: the session expires on the device by itself
    assert api.transport.session is None


async def test_properties_and_context(fake: FakeDevice) -> None:
    async with ClientSession() as session:
        async with Api3("192.168.1.13", session=session) as api:
            assert api.host == "192.168.1.13"
            assert api.session is session
            api.set_host(fake.host)
            fake.answer("GET", "/api/v3/health", json={"ok": True, "fw": "v3.4.5"})
            assert await api.health() == {"ok": True, "fw": "v3.4.5"}
        assert not session.closed


async def test_raw(fake: FakeDevice, api: Api3) -> None:
    fake.answer("GET", "/api/v3/zhbmap", json={"running": False})
    fake.answer("POST", "/api/v3/zhb/map/scan", json={"ok": True})
    assert await api.raw("GET", "/api/v3/zhbmap") == {"running": False}
    assert await api.raw("POST", "/api/v3/zhb/map/scan", json={}) == {"ok": True}
    assert fake.seen[-1].json == {}
