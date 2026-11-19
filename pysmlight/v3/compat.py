"""API v3 states in the models of API v2: ``Info``, ``Sensors``, ``SettingsEvent``.

The firmware's own API v2 layer (``src/web/services/svc_ha.cpp``, ``src/web/api_v2/v2_sse.cpp``)
fills ``/ha_info``, ``/ha_sensors`` and the ``SAVE_PARAMS`` events from the same services the v3
resources show; these functions do the same with the v3 resources, so a client can move to
API v3 and keep what it shows. Differences, as API v3 has them:

- ``zb_temp`` / ``zb_temp2``: not given. The radios are not measured: ``/ha_sensors`` sent an
  estimate made of the ESP32's temperature (minus 1 °C and a random 0.01..2.99).
- ``ram_total`` / ``psram_total`` are the heap sizes (``system.mem``), ``psram_total`` of API v2
  is the size of the PSRAM chip.
- ``wifi_status`` is ``WL_CONNECTED`` (3) or ``WL_DISCONNECTED`` (6) in a Wi-Fi station mode,
  ``None`` with the station off (API v2 sent the Arduino ``WiFi.status()`` code).
- ``radioModes``: the modes the radio offers (``radios[].modes``); ``multipan`` and
  ``remote_router`` are never offered in API v3.
- The U2L's PoE detection is not part of API v3 (``addons``: Ultima only).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..const import AmbiEffect, BleState, Pages, PppUSBState, Settings, WifiStatus
from ..models import (
    AmbilightPayload,
    BleFeatures,
    BleSession,
    Firmware,
    Info,
    Radio,
    Sensors,
    SettingsEvent,
)

JsonObject = dict[str, Any]

# RADIO_MODE_t: the numbers of API v2 (zb_type, radioModes, fwType)
MODE_NAMES: tuple[str, ...] = (
    "coordinator",
    "router",
    "thread_rcp",
    "multipan",
    "zigbee_hub",
    "zwave_eu",
    "zwave_us",
    "zwave_anz",
    "thread_br",
    "remote_router",
)
FW_CHANNELS: tuple[str, ...] = ("release", "dev", "custom")  # zb_channel 0..2
COORD_MODES: dict[str, int] = {"ethernet": 0, "wifi": 1, "usb": 2}
WIFI_MODES: dict[str, int] = {"off": 0, "sta": 1, "ap": 2, "ap_sta": 3}
BLE_STATES: dict[str, BleState] = {
    "idle": BleState.BLE_STATE_IDLE,
    "starting": BleState.BLE_STATE_STARTING,
    "running": BleState.BLE_STATE_STARTED,
    "error": BleState.BLE_STATE_ERROR,
}
# ppp_usb_state_t; "off" (the modem is switched off): it never started, idle
LTE_STATES: dict[str, PppUSBState] = {
    "off": PppUSBState.PPP_USB_STATE_IDLE,
    "idle": PppUSBState.PPP_USB_STATE_IDLE,
    "starting": PppUSBState.PPP_USB_STATE_STARTING,
    "connecting": PppUSBState.PPP_USB_STATE_CONNECTING,
    "connected": PppUSBState.PPP_USB_STATE_CONNECTED,
    "error": PppUSBState.PPP_USB_STATE_ERROR,
    "no_signal": PppUSBState.PPP_USB_STATE_NO_SIGNAL,
}
# UltimaWsMode_t: the index is the number of API v2 (ultLedMode)
AMB_EFFECTS: tuple[str, ...] = (
    "solid",
    "off",
    "blur",
    "rainbow",
    "breathing",
    "color_wipe",
    "comet",
    "fire",
    "twinkle",
    "police",
    "chase",
    "color_cycle",
    "gradient",
    "strobe",
    "warning",
    "error",
    "ok",
    "info",
)
AMB_STEADY = AMB_EFFECTS.index(
    "warning"
)  # the effects after it blink and are no setting
SLOT_TYPES: tuple[str, ...] = ("zwave", "rf", "diy")  # Ultima_addon_type_t (addon_type)
V2_FW_CHANNELS: tuple[str, ...] = ("any", "release", "dev")  # fw_ch of page 7


def _obj(value: Any) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _kb(value: Any) -> int | None:
    return value // 1024 if isinstance(value, int) else None


def _radio(r: Mapping[str, Any]) -> Radio:
    fw = _obj(r.get("fw"))
    version = fw.get("version")
    channel = fw.get("channel")
    mode = r.get("mode")
    modes = r.get("modes") or []
    return Radio(
        chip_index=r.get("idx"),
        zb_channel=FW_CHANNELS.index(channel) if channel in FW_CHANNELS else -1,
        zb_flash_size=r.get("flashKb"),
        zb_hw=r.get("chip"),
        zb_ram_size=r.get("ramKb"),
        # API v2 sent -1 for a firmware of unknown version: Info makes it "custom"
        zb_version=str(version) if version else "-1",
        zb_type=MODE_NAMES.index(mode) if mode in MODE_NAMES else -1,
        radioModes=[m in modes for m in MODE_NAMES],
    )


def _addons(
    system: Mapping[str, Any],
    addons: Mapping[str, Any] | None,
    lte: Mapping[str, Any] | None,
) -> dict[str, bool]:
    if addons:  # Ultima: the add-ons found and the slot's type
        result: dict[str, Any] = dict(_obj(addons.get("detected")))
        slot = addons.get("slot")
        if slot in SLOT_TYPES:
            result["addon_type"] = SLOT_TYPES.index(slot)
        return result
    if lte is not None and system.get("model") in ("SLZB-U2L", "SLZB-OBD2MQTT"):
        return {"lte": bool(lte.get("available"))}
    return {}


def info_from_v3(
    system: Mapping[str, Any],
    radios: Mapping[str, Any],
    network: Mapping[str, Any],
    updates: Mapping[str, Any],
    *,
    ble: Mapping[str, Any] | None = None,
    addons: Mapping[str, Any] | None = None,
    lte: Mapping[str, Any] | None = None,
) -> Info:
    """``Info`` of the resources ``system``, ``radios``, ``network``, ``updates`` (+ ``ble`` on
    S3, ``addons`` on the Ultima, ``lte`` on the U2L / OBD2MQTT)."""
    flags = _obj(system.get("flags"))
    mem = _obj(system.get("mem"))
    status = _obj(network.get("status"))
    wifi = _obj(status.get("wifi"))
    coord_mode = COORD_MODES.get(network.get("mode", ""))
    # API v2: the Wi-Fi address in every mode but Ethernet
    link = _obj(status.get("ethernet")) if coord_mode == 0 else wifi
    radio_list = [_radio(r) for r in radios.get("radios") or []]
    first = radio_list[0] if radio_list else Radio()
    psram = mem.get("psram")
    fw = system.get("fw") or ""
    return Info(
        addons=_addons(system, addons, lte),
        ble=BleFeatures(ble_enabled=ble.get("enabled"), proxy_enabled=ble.get("proxy"))
        if ble is not None
        else None,
        coord_mode=coord_mode,
        device_ip=link.get("ip"),
        fs_total=_kb(_obj(mem.get("fs")).get("total")),
        fw_channel="dev" if "dev" in fw else "release",
        hostname=system.get("name"),
        hw_version=str(system["hwRev"]) if "hwRev" in system else None,
        MAC=wifi.get("mac"),
        model=system.get("model"),
        ram_total=_kb(_obj(mem.get("ram")).get("total")),
        psram_total=_kb(_obj(psram).get("total")) if psram else 0,
        sel_fw_channel=updates.get("channel"),
        sw_version=fw or None,
        u_device=flags.get("u"),
        mr_device=flags.get("mr"),
        ult_device=flags.get("ult"),
        wifi_mode=WIFI_MODES.get(wifi.get("mode", "")),
        radios=radio_list,
        zb_channel=first.zb_channel,
        zb_flash_size=first.zb_flash_size,
        zb_hw=first.zb_hw,
        zb_ram_size=first.zb_ram_size,
        zb_version=first.zb_version,
        zb_type=first.zb_type,
    )


def _socket_uptime(
    radios: Mapping[str, Any], idx: int, uptime_ms: int | None
) -> int | None:
    for r in radios.get("radios") or []:
        if r.get("idx") != idx:
            continue
        sock = _obj(r.get("socket"))
        since = sock.get("sinceMs")
        if sock.get("clients") and isinstance(since, int) and uptime_ms is not None:
            return max(0, uptime_ms - since) // 1000
    return None


def ambilight_from_v3(ambilight: Mapping[str, Any]) -> AmbilightPayload:
    """The Ambilight state in the keys of API v2 page 21 (``ultLed*``)."""
    effect = ambilight.get("effect")
    direction = ambilight.get("direction")
    return AmbilightPayload(
        ultLedMode=AmbiEffect(AMB_EFFECTS.index(effect))
        if effect in AMB_EFFECTS
        else None,
        ultLedColor=ambilight.get("color"),
        ultLedColor2=ambilight.get("color2"),
        ultLedSpeed=ambilight.get("interval"),
        ultLedBri=ambilight.get("brightness"),
        ultLedDir=None if direction is None else int(direction == "reverse"),
    )


def ambilight_to_v3(payload: AmbilightPayload) -> JsonObject:
    """API v2 page 21 keys (``ultLed*``) as a v3 ``ambilight`` change."""
    body: JsonObject = {}
    if payload.ultLedMode is not None:
        body["effect"] = AMB_EFFECTS[int(payload.ultLedMode)]
    if payload.ultLedColor is not None:
        body["color"] = payload.ultLedColor
    if payload.ultLedColor2 is not None:
        body["color2"] = payload.ultLedColor2
    if payload.ultLedBri is not None:
        body["brightness"] = payload.ultLedBri
    if payload.ultLedSpeed is not None:
        body["interval"] = payload.ultLedSpeed  # ms per step, as /ha_sensors reports it
    if payload.ultLedDir is not None:
        body["direction"] = "reverse" if payload.ultLedDir else "forward"
    return body


def sensors_from_v3(
    system: Mapping[str, Any],
    radios: Mapping[str, Any],
    network: Mapping[str, Any],
    leds: Mapping[str, Any],
    updates: Mapping[str, Any],
    vpn: Mapping[str, Any],
    *,
    otbr: Mapping[str, Any] | None = None,
    ble: Mapping[str, Any] | None = None,
    ambilight: Mapping[str, Any] | None = None,
    lte: Mapping[str, Any] | None = None,
) -> Sensors:
    """``Sensors`` of the resources (``otbr`` while a radio runs the border router, ``ble`` on
    S3, ``ambilight`` and ``lte`` on the Ultima)."""
    mem = _obj(system.get("mem"))
    ram = _obj(mem.get("ram"))
    psram = _obj(mem.get("psram"))
    status = _obj(network.get("status"))
    wifi = _obj(status.get("wifi"))
    vpn_status = _obj(vpn.get("status"))
    uptime_ms = system.get("uptimeMs")
    if wifi.get("connected"):
        wifi_status: int | None = WifiStatus.WL_CONNECTED.value
    elif wifi.get("mode") in ("sta", "ap_sta"):
        wifi_status = WifiStatus.WL_DISCONNECTED.value
    else:
        wifi_status = None
    ble_status = _obj(ble.get("status")) if ble else {}
    lte_status = _obj(lte.get("status")) if lte is not None else {}
    return Sensors(
        esp32_temp=system.get("temp"),
        uptime=uptime_ms // 1000 if isinstance(uptime_ms, int) else 0,
        socket_uptime=_socket_uptime(radios, 0, uptime_ms),
        socket_uptime2=_socket_uptime(radios, 1, uptime_ms),
        socket_uptime3=_socket_uptime(radios, 2, uptime_ms),
        otbr_uptime=otbr.get("upS") if otbr else None,
        ram_usage=_kb(ram["total"] - ram["free"])
        if "total" in ram and "free" in ram
        else None,
        psram_usage=_kb(psram["total"] - psram["free"])
        if "total" in psram and "free" in psram
        else None,
        fs_used=_kb(_obj(mem.get("fs")).get("used")),
        ethernet=bool(_obj(status.get("ethernet")).get("connected")),
        wifi_connected=bool(wifi.get("connected")),
        wifi_status=wifi_status,
        vpn_status=_obj(vpn_status.get("wireguard")).get("state") == "up"
        or _obj(vpn_status.get("tailscale")).get("state") == "connected",
        disable_leds=leds.get("disabled"),
        night_mode=_obj(leds.get("nightMode")).get("enabled"),
        auto_zigbee=_obj(updates.get("autoRadio")).get("enabled"),
        vpn_enabled=vpn.get("type", "off") != "off",
        ble=BleSession(
            state=BLE_STATES.get(ble_status.get("state", "")),
            proxy_connected=ble_status.get("proxyConnected"),
        )
        if ble and ble.get("enabled")
        else None,
        ambilight=ambilight_from_v3(ambilight) if ambilight is not None else None,
        lte_detect=bool(lte_status.get("modem")) if lte is not None else None,
        lte_state=LTE_STATES.get(lte_status.get("state", ""))
        if lte is not None
        else None,
    )


def flash_mode(fw_type: int | None, current: str | None) -> str:
    """The radio's mode after a flash of firmware type ``fw_type`` (v2_http.cpp ``flashMode()``):
    its current one when the firmware is of the same kind (a hub's coordinator firmware, a border
    router's RCP firmware), else the mode of the type."""
    want = (
        MODE_NAMES[fw_type]
        if fw_type is not None and 0 <= fw_type < len(MODE_NAMES)
        else "coordinator"
    )
    same_kind = (want == "coordinator" and current == "zigbee_hub") or (
        want == "thread_rcp" and current == "thread_br"
    )
    return current if same_kind and current else want


def flash_body(firmware: Firmware, current_mode: str | None) -> JsonObject:
    """The v3 flash of a radio firmware of the update server's list (API v2 action 6)."""
    body: JsonObject = {
        "url": firmware.link,
        "mode": flash_mode(firmware.type, current_mode),
        "channel": "release" if firmware.prod else "dev",
    }
    if firmware.ver and str(firmware.ver).isdigit():
        body["version"] = int(firmware.ver)
    if firmware.baud:
        body["baud"] = firmware.baud
    return body


# ---- SAVE_PARAMS of API v2 from the pushes of v3 resources (v2_sse.cpp cacheFrom()) ----

SETTINGS_PAGES: dict[str, Pages] = {
    "leds": Pages.API2_PAGE_SETTINGS_LED,
    "updates": Pages.API2_PAGE_SETTINGS_OTA,
    "vpn": Pages.API2_PAGE_VPN,
    "ambilight": Pages.API2_PAGE_AMBILIGHT,
    "ble": Pages.API2_PAGE_BLE,
}
# pages whose SAVE_PARAMS said needReboot (what the old pages answered)
REBOOT_PAGES = (Pages.API2_PAGE_SETTINGS_OTA, Pages.API2_PAGE_BLE)


def _color(value: Any) -> int | None:
    if isinstance(value, str) and len(value) == 7 and value.startswith("#"):
        try:
            return int(value[1:], 16)
        except ValueError:
            return None
    return None


def v2_settings(resource: str, state: Mapping[str, Any]) -> dict[str, Any]:
    """The settings of a resource in the keys and types of API v2 ``SAVE_PARAMS``."""
    out: dict[str, Any] = {}
    if resource == "leds":
        if isinstance(state.get("disabled"), bool):
            out["disableLeds"] = state["disabled"]
        if isinstance(_obj(state.get("nightMode")).get("enabled"), bool):
            out["nightMode"] = state["nightMode"]["enabled"]
    elif resource == "updates":
        if isinstance(_obj(state.get("autoRadio")).get("enabled"), bool):
            out["enabled"] = state["autoRadio"]["enabled"]
        if state.get("channel") in V2_FW_CHANNELS:
            out["fw_ch"] = V2_FW_CHANNELS.index(state["channel"])
    elif resource == "vpn":
        if isinstance(state.get("type"), str):
            out["enabled"] = state["type"] == "wireguard"
    elif resource == "ambilight":
        effect = state.get("effect")
        if effect in AMB_EFFECTS[:AMB_STEADY]:
            out["ultLedMode"] = AMB_EFFECTS.index(effect)
        for key, field in (("ultLedColor", "color"), ("ultLedColor2", "color2")):
            color = _color(state.get(field))
            if color is not None:
                out[key] = color
        for key, field in (("ultLedBri", "brightness"), ("ultLedSpeed", "interval")):
            if isinstance(state.get(field), int):
                out[key] = state[field]
        if isinstance(state.get("direction"), str):
            out["ultLedDir"] = int(state["direction"] == "reverse")
    elif resource == "ble":
        for key, field in (("bleEn", "enabled"), ("blePrxEn", "proxy")):
            if isinstance(state.get(field), bool):
                out[key] = state[field]
        for key, field in (
            ("bleScanItvl", "scanInterval"),
            ("bleScanWin", "scanWindow"),
        ):
            if isinstance(state.get(field), int):
                out[key] = state[field]
    return out


def v2_changes(
    resource: str, before: Mapping[str, Any] | None, after: Mapping[str, Any]
) -> dict[str, Any]:
    """What changed between two states, in the keys of ``SAVE_PARAMS`` (nothing for the first)."""
    if before is None:
        return {}
    old = v2_settings(resource, before)
    return {
        k: v
        for k, v in v2_settings(resource, after).items()
        if k in old and old[k] != v
    }


def settings_events(
    page: Pages, changes: Mapping[str, Any], origin: str | None
) -> list[tuple[Settings, SettingsEvent]]:
    """One ``SettingsEvent`` per changed setting a :class:`Settings` names (as ``sseClient`` makes them)."""
    events = []
    for setting in Settings:
        key_page, key = setting.value
        if key_page == page and key in changes:
            events.append(
                (
                    setting,
                    SettingsEvent(
                        page=page.value,
                        origin=origin,
                        needReboot=page in REBOOT_PAGES,
                        setting={key: changes[key]},
                    ),
                )
            )
    return events
