"""API v3 states in the models of API v2 (``Info``, ``Sensors``, ``SAVE_PARAMS``).

The fixtures are answers of the firmware's mock (``webui/mock/server.mjs``) for an Ultima3 and a
classic SLZB-06; the expected values are worked out from them by hand.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from pysmlight.const import (
    AmbiEffect,
    BleState,
    Pages,
    PppUSBState,
    Settings,
    WifiStatus,
)
from pysmlight.models import AmbilightPayload, Firmware, Radio
from pysmlight.v3 import compat
from pysmlight.v3.compat import (
    ambilight_from_v3,
    ambilight_to_v3,
    flash_body,
    flash_mode,
    info_from_v3,
    sensors_from_v3,
    settings_events,
    v2_changes,
    v2_settings,
)

from . import load_fixture


def fx(model: str, resource: str) -> dict[str, Any]:
    return json.loads(load_fixture(f"v3/{model}-{resource}.json"))


def ultima(resource: str) -> dict[str, Any]:
    return fx("ultima3", resource)


def test_info_ultima3() -> None:
    info = info_from_v3(
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("updates"),
        ble=ultima("ble"),
        addons=ultima("addons"),
    )
    assert info.model == "SLZB-Ultima3"
    assert info.hostname == "SLZB-Ultima3"
    assert info.sw_version == "v3.4.5.dev0"
    assert info.fw_channel == "dev"
    assert info.sel_fw_channel == "release"
    assert info.hw_version == "1.04"
    assert info.MAC == "58:E6:C5:46:54:34"  # the Wi-Fi MAC, as /ha_info
    assert info.device_ip == "192.168.1.13"
    assert info.coord_mode == 0
    assert info.wifi_mode == 0
    assert (info.ram_total, info.psram_total, info.fs_total) == (289, 1870, 3456)
    assert (info.u_device, info.mr_device, info.ult_device) == (True, True, True)
    assert info.addons == {
        "zwave": True,
        "lte": False,
        "poe": False,
        "mic": False,
        "addon_type": 0,
    }
    assert info.ble is not None
    assert (info.ble.ble_enabled, info.ble.proxy_enabled) == (True, True)
    assert info.has_peripherals
    assert len(info.radios) == 3
    r1, r2, r3 = info.radios
    assert (r1.chip_index, r1.zb_hw, r1.zb_type, r1.zb_version, r1.zb_channel) == (
        0,
        "EFR32MG24",
        2,
        "20251218",
        0,
    )
    assert (r1.zb_flash_size, r1.zb_ram_size) == (1536, 256)
    # coordinator, router, thread_rcp, -, zigbee_hub, -, -, -, thread_br, -
    assert r1.radioModes == [
        True,
        True,
        True,
        False,
        True,
        False,
        False,
        False,
        True,
        False,
    ]
    assert (r2.zb_hw, r2.zb_type, r2.zb_channel, r2.zb_version) == (
        "CC2674P10",
        0,
        1,
        "20260311",
    )
    assert (r3.zb_hw, r3.zb_type) == ("EFR32ZG23", 5)
    assert r3.radioModes == [False] * 5 + [True, True, True] + [False, False]
    # the top-level zb_* fields are radio 1's (API v2 before multi radios)
    assert (info.zb_hw, info.zb_type, info.zb_version) == ("EFR32MG24", 2, "20251218")


def test_info_ultima3_without_zwave_addon() -> None:
    addons = ultima("addons")
    addons["detected"]["zwave"] = False
    addons["slot"] = "rf"
    info = info_from_v3(
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("updates"),
        addons=addons,
    )
    assert info.addons["addon_type"] == 1
    assert len(info.radios) == 2  # Info drops the third radio without the Z-Wave add-on
    addons["slot"] = "laser"  # a slot type of a newer firmware: no number of API v2
    other = info_from_v3(
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("updates"),
        addons=addons,
    )
    assert "addon_type" not in other.addons


def test_info_slzb06() -> None:
    info = info_from_v3(
        fx("slzb06", "system"),
        fx("slzb06", "radios"),
        fx("slzb06", "network"),
        fx("slzb06", "updates"),
    )
    assert info.model == "SLZB-06"
    assert info.psram_total == 0  # what /ha_info sends without PSRAM
    assert info.ble is None
    assert info.addons == {}
    assert (info.u_device, info.mr_device, info.ult_device) == (False, False, False)
    assert not info.has_peripherals
    assert [r.zb_hw for r in info.radios] == ["CC2652P"]
    assert info.radios[0].radioModes == [True, True, True, False, True] + [False] * 5


def test_info_address_follows_the_connection_mode() -> None:
    network = ultima("network")
    network["status"]["wifi"].update(connected=True, ip="192.168.1.77", mode="ap_sta")
    for mode, coord, ip in (
        ("ethernet", 0, "192.168.1.13"),
        ("wifi", 1, "192.168.1.77"),
        ("usb", 2, "192.168.1.77"),
    ):
        network["mode"] = mode
        info = info_from_v3(
            ultima("system"), ultima("radios"), network, ultima("updates")
        )
        assert (info.coord_mode, info.device_ip, info.wifi_mode) == (coord, ip, 3)


def test_info_radio_without_known_firmware() -> None:
    radios = ultima("radios")
    radios["radios"][0]["fw"].update(version=None, channel=None)
    radios["radios"][1]["fw"]["channel"] = None
    radios["radios"][1]["mode"] = "unknown"
    info = info_from_v3(ultima("system"), radios, ultima("network"), ultima("updates"))
    first, second = info.radios[:2]
    # as API v2's -1: no version, the "custom" channel
    assert (first.zb_version, first.zb_channel) == (None, 2)
    assert (second.zb_version, second.zb_channel, second.zb_type) == (
        "20260311",
        -1,
        -1,
    )


def test_info_u2l_lte_addon_and_no_radio() -> None:
    system = ultima("system")
    system.update(model="SLZB-U2L", name="SLZB-U2L")
    system["flags"].update(mr=False, ult=False)
    lte = ultima("lte")
    lte["available"] = True
    info = info_from_v3(
        system, {"radios": []}, ultima("network"), ultima("updates"), lte=lte
    )
    assert info.addons == {"lte": True}
    # no radio: Info builds the one of API v2 before multi radios
    assert info.radios == [Radio(chip_index=0)]
    other = info_from_v3(
        ultima("system"), {"radios": []}, ultima("network"), ultima("updates"), lte=lte
    )
    assert (
        other.addons == {}
    )  # an LTE resource of another model is no add-on of /ha_info


def test_sensors_ultima3() -> None:
    sensors = sensors_from_v3(
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("leds"),
        ultima("updates"),
        ultima("vpn"),
        otbr=ultima("otbr"),
        ble=ultima("ble"),
        ambilight=ultima("ambilight"),
        lte=ultima("lte"),
    )
    assert sensors.esp32_temp == 42.5
    assert sensors.zb_temp is None
    assert sensors.uptime == 72  # 72460 ms
    # radio 2 has a client since uptime 1500 ms: (72460 - 1500) // 1000
    assert (sensors.socket_uptime, sensors.socket_uptime2, sensors.socket_uptime3) == (
        None,
        70,
        None,
    )
    assert sensors.otbr_uptime == 3600
    assert sensors.ram_usage == (296531 - 135246) // 1024
    assert sensors.psram_usage == (1915028 - 1546214) // 1024
    assert sensors.fs_used == 466944 // 1024
    assert (sensors.ethernet, sensors.wifi_connected, sensors.wifi_status) == (
        True,
        False,
        None,
    )
    assert (sensors.vpn_enabled, sensors.vpn_status) == (
        True,
        True,
    )  # Tailscale connected
    assert (sensors.disable_leds, sensors.night_mode, sensors.auto_zigbee) == (
        False,
        False,
        False,
    )
    assert sensors.ble is not None
    assert (sensors.ble.state, sensors.ble.proxy_connected) == (
        BleState.BLE_STATE_STARTED,
        False,
    )
    assert sensors.ambilight == AmbilightPayload(
        ultLedMode=AmbiEffect.WSULT_RAINBOW,
        ultLedColor="#00ff00",
        ultLedColor2="#0000ff",
        ultLedSpeed=50,
        ultLedBri=77,
        ultLedDir=0,
    )
    assert (sensors.lte_detect, sensors.lte_state) == (
        False,
        PppUSBState.PPP_USB_STATE_IDLE,
    )


def test_sensors_slzb06() -> None:
    sensors = sensors_from_v3(
        fx("slzb06", "system"),
        fx("slzb06", "radios"),
        fx("slzb06", "network"),
        fx("slzb06", "leds"),
        fx("slzb06", "updates"),
        fx("slzb06", "vpn"),
    )
    assert sensors.uptime == 2
    assert sensors.psram_usage is None
    assert (sensors.ble, sensors.ambilight, sensors.lte_detect, sensors.lte_state) == (
        None,
        None,
        None,
        None,
    )
    assert (sensors.vpn_enabled, sensors.vpn_status) == (False, False)
    assert sensors.otbr_uptime is None


def test_sensors_wifi_and_vpn_states() -> None:
    network = ultima("network")
    vpn = ultima("vpn")
    vpn["type"] = "wireguard"
    vpn["status"]["wireguard"]["state"] = "up"
    vpn["status"]["tailscale"]["state"] = "disabled"
    args = (
        ultima("system"),
        ultima("radios"),
        network,
        ultima("leds"),
        ultima("updates"),
        vpn,
    )
    network["status"]["wifi"].update(mode="sta", connected=True)
    assert sensors_from_v3(*args).wifi_status == WifiStatus.WL_CONNECTED.value
    network["status"]["wifi"]["connected"] = False
    assert sensors_from_v3(*args).wifi_status == WifiStatus.WL_DISCONNECTED.value
    assert sensors_from_v3(*args).vpn_status is True
    vpn["status"]["wireguard"]["state"] = "connecting"
    assert sensors_from_v3(*args).vpn_status is False


def test_sensors_ble_off_and_states() -> None:
    ble = ultima("ble")
    base = (
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("leds"),
        ultima("updates"),
        ultima("vpn"),
    )
    ble["enabled"] = False
    # /ha_sensors only while BLE runs
    assert sensors_from_v3(*base, ble=ble).ble is None
    ble["enabled"] = True
    ble["status"]["state"] = "error"
    session = sensors_from_v3(*base, ble=ble).ble
    assert session is not None and session.state == BleState.BLE_STATE_ERROR


def test_sensors_without_memory_or_clock_values() -> None:
    system = ultima("system")
    del system["uptimeMs"]
    system["mem"] = {}
    s = sensors_from_v3(
        system,
        ultima("radios"),
        ultima("network"),
        ultima("leds"),
        ultima("updates"),
        ultima("vpn"),
    )
    assert (s.uptime, s.socket_uptime2, s.ram_usage, s.psram_usage, s.fs_used) == (
        0,
        None,
        None,
        None,
        None,
    )


def test_lte_states() -> None:
    base = (
        ultima("system"),
        ultima("radios"),
        ultima("network"),
        ultima("leds"),
        ultima("updates"),
        ultima("vpn"),
    )
    lte = ultima("lte")
    lte["status"] = {"state": "connected", "modem": True}
    s = sensors_from_v3(*base, lte=lte)
    assert (s.lte_detect, s.lte_state) == (True, PppUSBState.PPP_USB_STATE_CONNECTED)
    lte["status"]["state"] = "no_signal"
    assert (
        sensors_from_v3(*base, lte=lte).lte_state == PppUSBState.PPP_USB_STATE_NO_SIGNAL
    )


def test_ambilight_both_ways() -> None:
    payload = AmbilightPayload(
        ultLedMode=AmbiEffect.WSULT_GRADIENT_SCROLL,
        ultLedColor="#112233",
        ultLedColor2="#445566",
        ultLedSpeed=20,
        ultLedBri=255,
        ultLedDir=1,
    )
    body = ambilight_to_v3(payload)
    assert body == {
        "effect": "gradient",
        "color": "#112233",
        "color2": "#445566",
        "brightness": 255,
        "interval": 20,
        "direction": "reverse",
    }
    assert ambilight_from_v3(body) == payload
    assert ambilight_to_v3(AmbilightPayload(ultLedDir=0)) == {"direction": "forward"}
    assert ambilight_to_v3(AmbilightPayload()) == {}
    unknown = ambilight_from_v3({"effect": "sparkle"})
    assert (unknown.ultLedMode, unknown.ultLedDir) == (None, None)


@pytest.mark.parametrize(
    ("fw_type", "current", "mode"),
    [
        (0, "zigbee_hub", "zigbee_hub"),  # coordinator firmware keeps the hub
        (0, "router", "coordinator"),
        (2, "thread_br", "thread_br"),  # RCP firmware keeps the border router
        (2, "coordinator", "thread_rcp"),
        (1, "coordinator", "router"),
        (5, None, "zwave_eu"),
        (None, "router", "coordinator"),
        (42, "router", "coordinator"),
        (0, None, "coordinator"),
    ],
)
def test_flash_mode(fw_type: int | None, current: str | None, mode: str) -> None:
    assert flash_mode(fw_type, current) == mode


def test_flash_body() -> None:
    fw = Firmware(
        mode="ZB",
        type=0,
        rev="20250212",
        link="https://u/ncp.gbl",
        prod=True,
        baud=115200,
    )
    assert flash_body(fw, "coordinator") == {
        "url": "https://u/ncp.gbl",
        "mode": "coordinator",
        "channel": "release",
        "version": 20250212,
        "baud": 115200,
    }
    dev = Firmware(mode="ZB", type=2, ver="beta", link="https://u/rcp.gbl", dev=True)
    assert flash_body(dev, "thread_br") == {
        "url": "https://u/rcp.gbl",
        "mode": "thread_br",
        "channel": "dev",
    }


def test_v2_settings_of_each_page() -> None:
    assert v2_settings("leds", ultima("leds")) == {
        "disableLeds": False,
        "nightMode": False,
    }
    assert v2_settings("updates", ultima("updates")) == {"enabled": False, "fw_ch": 1}
    assert v2_settings("vpn", ultima("vpn")) == {
        "enabled": False
    }  # Tailscale is not "enabled"
    assert v2_settings("vpn", {"type": "wireguard"}) == {"enabled": True}
    assert v2_settings("ambilight", ultima("ambilight")) == {
        "ultLedMode": 3,
        "ultLedColor": 0x00FF00,
        "ultLedColor2": 0x0000FF,
        "ultLedBri": 77,
        "ultLedSpeed": 50,
        "ultLedDir": 0,
    }
    assert v2_settings("ble", ultima("ble")) == {
        "bleEn": True,
        "blePrxEn": True,
        "bleScanItvl": 50,
        "bleScanWin": 30,
    }
    assert v2_settings("system", ultima("system")) == {}
    # a system effect blinks and is no setting; a broken colour is left out
    assert (
        v2_settings(
            "ambilight", {"effect": "warning", "color": "#12345", "color2": "#zzzzzz"}
        )
        == {}
    )
    assert v2_settings("updates", {"channel": "beta"}) == {}
    assert v2_settings("vpn", {"type": None}) == {}
    assert (
        v2_settings("ble", {"enabled": "yes", "proxy": 1, "scanInterval": "50"}) == {}
    )


def test_v2_changes() -> None:
    leds = ultima("leds")
    after = copy.deepcopy(leds)
    after["disabled"] = True
    assert (
        v2_changes("leds", None, after) == {}
    )  # the first state: no change (v2_sse.cpp cache)
    assert v2_changes("leds", leds, after) == {"disableLeds": True}
    assert v2_changes("leds", leds, leds) == {}
    assert v2_changes("leds", {}, after) == {}  # a key not known before is no change


def test_settings_events() -> None:
    events = settings_events(
        Pages.API2_PAGE_SETTINGS_LED, {"disableLeds": True, "nightMode": False}, "ui"
    )
    assert [(s, e.page, e.origin, e.needReboot, e.setting) for s, e in events] == [
        (Settings.DISABLE_LEDS, 8, "ui", False, {"disableLeds": True}),
        (Settings.NIGHT_MODE, 8, "ui", False, {"nightMode": False}),
    ]
    ota = settings_events(
        Pages.API2_PAGE_SETTINGS_OTA, {"enabled": True, "fw_ch": 2}, None
    )
    assert [(s, e.needReboot, e.setting) for s, e in ota] == [
        (Settings.ZB_AUTOUPDATE, True, {"enabled": True})
    ]
    assert settings_events(Pages.API2_PAGE_AMBILIGHT, {"ultLedBri": 1}, "mqtt") == []


def test_tables_match_the_v2_enums() -> None:
    """The name tables follow the firmware's enums, which the v2 constants number."""
    assert compat.MODE_NAMES[8] == "thread_br" and len(compat.MODE_NAMES) == 10
    assert compat.AMB_EFFECTS.index("warning") == AmbiEffect.WSULT_SYS_WARNING
    assert len(compat.AMB_EFFECTS) == len(AmbiEffect)
