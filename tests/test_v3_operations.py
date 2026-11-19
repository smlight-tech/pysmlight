"""Every operation of API v3 has a method of the client, and the method sends what the operation
takes: the method, the path (percent-encoded segments), the query and the body.

``fixtures/v3/operations.txt`` is the operation list of the firmware's OpenAPI description
(``docs/design/web-api-v3.openapi.yaml``, ``scripts/v3_operations.py``): a new route of the
firmware fails ``test_every_operation_has_a_call`` until the client has a method for it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any

import pytest

from pysmlight import Api3
from pysmlight.v3.transport import RawResponse

from .v3_device import Answer, FakeDevice

IEEE = "0x00124b0012345678"
ZIP = b"PK\x03\x04" + bytes(range(64))
IMAGE = b"\xe9\x06\x02\x20" + bytes(256)
BACKUP = b"SMBK\x01\x00" + bytes(32)
NO_BODY = object()
OK = {
    "ok": True,
    "needReboot": False,
}  # what the fake answers every request of these tests


@dataclass
class Op:
    id: str
    call: Callable[[Api3], Awaitable[Any]]
    method: str
    path: str
    query: dict[str, str] | None = None
    json: Any = NO_BODY
    data: bytes | None = None
    content_type: str | None = None
    result: Any = field(
        default_factory=lambda: OK
    )  # the answer (auth routes: the fake's sign-in)


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def login_body(body: dict[str, Any]) -> bool:
    """The sign-in of user ``admin`` with password ``secret`` to the fake's challenge."""
    ha1 = md5("admin:slzb:secret")
    ha2 = md5("POST:/api/v3/auth/login")
    expected = md5(f"{ha1}:{body['nonce']}:00000001:{body['cnonce']}:auth:{ha2}")
    return (
        set(body) == {"user", "nonce", "cnonce", "nc", "response"}
        and body["user"] == "admin"
        and body["nc"] == "00000001"
        and body["response"] == expected
    )


OPS: list[Op] = [
    # ---- core ----
    Op("api_v3_getHealth", lambda a: a.health(), "GET", "/api/v3/health"),
    Op(
        "api_v3_webAuthGetState",
        lambda a: a.auth.get(),
        "GET",
        "/api/v3/auth",
        result={"enabled": False, "signedIn": False},
    ),
    Op(
        "api_v3_webAuthGetChallenge",
        lambda a: a.auth.challenge(),
        "GET",
        "/api/v3/auth/challenge",
        result=lambda r: (
            set(r) == {"realm", "qop", "nonce", "opaque"} and r["realm"] == "slzb"
        ),
    ),
    Op(
        "api_v3_webAuthPostLogin",
        lambda a: a.auth.login("admin", "secret"),
        "POST",
        "/api/v3/auth/login",
        json=login_body,
        result=None,
    ),
    Op(
        "api_v3_webAuthPostLogout",
        lambda a: a.auth.logout(),
        "POST",
        "/api/v3/auth/logout",
        result=None,
    ),
    # ---- system ----
    Op("system_getSystem", lambda a: a.system.get(), "GET", "/api/v3/system"),
    Op(
        "general_postReboot",
        lambda a: a.system.reboot(),
        "POST",
        "/api/v3/system/reboot",
    ),
    Op(
        "settings_getCrashDump",
        lambda a: a.system.crash_dump(),
        "GET",
        "/api/v3/system/crash-dump",
    ),
    Op("general_getGeneral", lambda a: a.general.get(), "GET", "/api/v3/general"),
    Op(
        "general_patchGeneral",
        lambda a: a.general.patch(hostname="slzb-kitchen", analytics=False),
        "PATCH",
        "/api/v3/general",
        json={"hostname": "slzb-kitchen", "analytics": False},
    ),
    Op(
        "general_postCalibrate",
        lambda a: a.general.temp_calibration(21.5),
        "POST",
        "/api/v3/general/temp-calibration",
        json={"roomTemp": 21.5},
    ),
    Op("general_getUi", lambda a: a.ui.get(), "GET", "/api/v3/ui"),
    Op(
        "general_patchUi",
        lambda a: a.ui.patch(theme="dark", lang="UA"),
        "PATCH",
        "/api/v3/ui",
        json={"theme": "dark", "lang": "UA"},
    ),
    Op("general_getDashboard", lambda a: a.dashboard.get(), "GET", "/api/v3/dashboard"),
    Op(
        "general_patchDashboard",
        lambda a: a.dashboard.set_cards(["system", f"zhb.{IEEE}"]),
        "PATCH",
        "/api/v3/dashboard",
        json={"cards": ["system", f"zhb.{IEEE}"]},
    ),
    Op(
        "general_patchDashboard",
        lambda a: a.dashboard.set_cards(None),
        "PATCH",
        "/api/v3/dashboard",
        json={"cards": None},
    ),
    Op("settings_get_time", lambda a: a.time.get(), "GET", "/api/v3/time"),
    Op(
        "settings_patch_time",
        lambda a: a.time.patch(tz="EET-2EEST,M3.5.0/3,M10.5.0/4", zone="Europe/Kyiv"),
        "PATCH",
        "/api/v3/time",
        json={"tz": "EET-2EEST,M3.5.0/3,M10.5.0/4", "zone": "Europe/Kyiv"},
    ),
    Op("settings_get_leds", lambda a: a.leds.get(), "GET", "/api/v3/leds"),
    Op(
        "settings_patch_leds",
        lambda a: a.leds.patch(nightMode={"enabled": True, "start": 22, "end": 7}),
        "PATCH",
        "/api/v3/leds",
        json={"nightMode": {"enabled": True, "start": 22, "end": 7}},
    ),
    Op("settings_get_syslog", lambda a: a.syslog.get(), "GET", "/api/v3/syslog"),
    Op(
        "settings_patch_syslog",
        lambda a: a.syslog.patch({"enabled": True, "server": "10.0.0.2"}, port=514),
        "PATCH",
        "/api/v3/syslog",
        json={"enabled": True, "server": "10.0.0.2", "port": 514},
    ),
    Op("settings_getLogs", lambda a: a.logs.text(), "GET", "/api/v3/logs"),
    Op(
        "settings_postLogsClear", lambda a: a.logs.clear(), "POST", "/api/v3/logs/clear"
    ),
    Op("security_getSecurity", lambda a: a.security.get(), "GET", "/api/v3/security"),
    Op(
        "security_patchSecurity",
        lambda a: a.security.patch(webOffWhileSocket=True),
        "PATCH",
        "/api/v3/security",
        json={"webOffWhileSocket": True},
    ),
    Op("maintenance_getUpdates", lambda a: a.updates.get(), "GET", "/api/v3/updates"),
    Op(
        "maintenance_patchUpdates",
        lambda a: a.updates.patch(channel="dev"),
        "PATCH",
        "/api/v3/updates",
        json={"channel": "dev"},
    ),
    Op(
        "maintenance_postChecked",
        lambda a: a.updates.checked("radio2"),
        "POST",
        "/api/v3/updates/checked",
        json={"target": "radio2"},
    ),
    Op("maintenance_getOta", lambda a: a.ota.get(), "GET", "/api/v3/ota"),
    Op(
        "maintenance_postOtaUrl",
        lambda a: a.ota.from_url("https://updates.smlight.tech/fw/core.bin"),
        "POST",
        "/api/v3/ota/url",
        json={"url": "https://updates.smlight.tech/fw/core.bin"},
    ),
    Op(
        "maintenance_postOtaUpload",
        lambda a: a.ota.upload(IMAGE),
        "POST",
        "/api/v3/ota/upload",
        data=IMAGE,
        content_type="application/octet-stream",
    ),
    Op("maintenance_getBackup", lambda a: a.backup.download(), "GET", "/api/v3/backup"),
    Op(
        "maintenance_postRestore",
        lambda a: a.backup.restore(BACKUP),
        "POST",
        "/api/v3/backup/restore",
        data=BACKUP,
        content_type="application/octet-stream",
    ),
    Op("info_getWhatsNew", lambda a: a.whatsnew.get(), "GET", "/api/v3/whatsnew"),
    Op(
        "info_postWhatsNewSeen",
        lambda a: a.whatsnew.seen(),
        "POST",
        "/api/v3/whatsnew/seen",
    ),
    Op("info_getFeedback", lambda a: a.feedback.get(), "GET", "/api/v3/feedback"),
    Op(
        "info_postFeedback",
        lambda a: a.feedback.send(
            "idea", "Ünïcödé & a=b", email="me@example.com", name="Tester"
        ),
        "POST",
        "/api/v3/feedback",
        json={
            "type": "idea",
            "message": "Ünïcödé & a=b",
            "email": "me@example.com",
            "name": "Tester",
        },
    ),
    # ---- paths outside /api/v3 ----
    Op(
        "legacy_webhook",
        lambda a: a.legacy.webhook(params={"cmd": "on", "n": 2}),
        "GET",
        "/script/webhook",
        query={"cmd": "on", "n": "2"},
    ),
    Op(
        "legacy_webhook_post",
        lambda a: a.legacy.webhook(
            "POST", data="cmd=on", content_type="application/x-www-form-urlencoded"
        ),
        "POST",
        "/script/webhook",
        data=b"cmd=on",
        content_type="application/x-www-form-urlencoded",
    ),
    Op("legacy_metrics", lambda a: a.legacy.metrics(), "GET", "/metrics"),
    Op("legacy_getConfig", lambda a: a.legacy.config(), "GET", "/config"),
    Op("legacy_crashDump", lambda a: a.legacy.crash_dump(), "GET", "/crash_dump"),
    Op(
        "legacy_debugIpv6",
        lambda a: a.legacy.debug_ipv6(clear=True),
        "GET",
        "/debug/ipv6",
        query={"clear": "1"},
    ),
    # ---- network ----
    Op("network_getNetwork", lambda a: a.network.get(), "GET", "/api/v3/network"),
    Op(
        "network_patchNetwork",
        lambda a: a.network.patch(wifi={"ssid": "Home", "password": "12345678"}),
        "PATCH",
        "/api/v3/network",
        json={"wifi": {"ssid": "Home", "password": "12345678"}},
    ),
    Op(
        "network_postWifiScan",
        lambda a: a.network.wifi_scan(),
        "POST",
        "/api/v3/network/wifi/scan",
    ),
    Op("network_getInternet", lambda a: a.internet.get(), "GET", "/api/v3/internet"),
    Op(
        "network_postInternetCheck",
        lambda a: a.internet.check(),
        "POST",
        "/api/v3/internet/check",
    ),
    Op("network_getDdns", lambda a: a.ddns.get(), "GET", "/api/v3/ddns"),
    Op(
        "network_patchDdns",
        lambda a: a.ddns.patch(interval=300),
        "PATCH",
        "/api/v3/ddns",
        json={"interval": 300},
    ),
    Op(
        "network_postDdnsUpdate",
        lambda a: a.ddns.update(),
        "POST",
        "/api/v3/ddns/update",
    ),
    Op("network_getBridge", lambda a: a.bridge.get(), "GET", "/api/v3/bridge"),
    Op(
        "network_patchBridge",
        lambda a: a.bridge.patch(enabled=True, channel=6),
        "PATCH",
        "/api/v3/bridge",
        json={"enabled": True, "channel": 6},
    ),
    Op(
        "network_getPortFwd",
        lambda a: a.portforward.get(),
        "GET",
        "/api/v3/portforward",
    ),
    Op(
        "network_putPortFwd",
        lambda a: a.portforward.put(
            [
                {
                    "en": True,
                    "name": "cam",
                    "proto": 1,
                    "iface": 0,
                    "ext": 8554,
                    "to": "192.168.4.2",
                    "int": 554,
                }
            ]
        ),
        "PUT",
        "/api/v3/portforward",
        json={
            "rules": [
                {
                    "en": True,
                    "name": "cam",
                    "proto": 1,
                    "iface": 0,
                    "ext": 8554,
                    "to": "192.168.4.2",
                    "int": 554,
                }
            ]
        },
    ),
    Op("network_getLte", lambda a: a.lte.get(), "GET", "/api/v3/lte"),
    Op(
        "network_patchLte",
        lambda a: a.lte.patch(apn="internet", primary=False),
        "PATCH",
        "/api/v3/lte",
        json={"apn": "internet", "primary": False},
    ),
    Op(
        "network_postLteRestart",
        lambda a: a.lte.restart(),
        "POST",
        "/api/v3/lte/restart",
    ),
    Op("network_getSms", lambda a: a.sms.get(), "GET", "/api/v3/sms"),
    Op(
        "network_postSmsRefresh",
        lambda a: a.sms.refresh(),
        "POST",
        "/api/v3/sms/refresh",
    ),
    Op(
        "network_postSmsDelete",
        lambda a: a.sms.delete(3),
        "POST",
        "/api/v3/sms/delete",
        json={"i": 3},
    ),
    Op(
        "network_postSmsDeleteAll",
        lambda a: a.sms.delete_all(),
        "POST",
        "/api/v3/sms/delete-all",
    ),
    Op(
        "network_postSmsSend",
        lambda a: a.sms.send("+380501234567", "Door open"),
        "POST",
        "/api/v3/sms/send",
        json={"number": "+380501234567", "text": "Door open"},
    ),
    Op("network_getVpn", lambda a: a.vpn.get(), "GET", "/api/v3/vpn"),
    Op(
        "network_patchVpn",
        lambda a: a.vpn.patch(type="wireguard", wireguard={"port": 51820}),
        "PATCH",
        "/api/v3/vpn",
        json={"type": "wireguard", "wireguard": {"port": 51820}},
    ),
    Op(
        "network_postVpnKeys",
        lambda a: a.vpn.wireguard_keys(),
        "POST",
        "/api/v3/vpn/wireguard/keys",
    ),
    Op("zhb_getMqtt", lambda a: a.mqtt.get(), "GET", "/api/v3/mqtt"),
    Op(
        "zhb_patchMqtt",
        lambda a: a.mqtt.patch(host="broker.lan", port=1883, qos=1),
        "PATCH",
        "/api/v3/mqtt",
        json={"host": "broker.lan", "port": 1883, "qos": 1},
    ),
    # ---- radios ----
    Op("radios_getRadios", lambda a: a.radios.get(), "GET", "/api/v3/radios"),
    Op(
        "radios_patchRadios",
        lambda a: a.radios.patch_sockets(use_packets=True),
        "PATCH",
        "/api/v3/radios",
        json={"sockets": {"usePackets": True}},
    ),
    Op(
        "radios_patchRadio",
        lambda a: a.radios.patch(2, baud=460800, hw_flow=True),
        "PATCH",
        "/api/v3/radios/2",
        json={"baud": 460800, "hwFlow": True},
    ),
    Op(
        "radios_postRestart",
        lambda a: a.radios.restart(1),
        "POST",
        "/api/v3/radios/1/restart",
    ),
    Op(
        "radios_postBootloader",
        lambda a: a.radios.bootloader(2),
        "POST",
        "/api/v3/radios/2/bootloader",
    ),
    Op(
        "radios_postRejoin",
        lambda a: a.radios.rejoin(3),
        "POST",
        "/api/v3/radios/3/rejoin",
    ),
    Op(
        "radios_postHex",
        lambda a: a.radios.send_hex(1, "FE 00 21 01 20"),
        "POST",
        "/api/v3/radios/1/hex",
        json={"hex": "FE 00 21 01 20"},
    ),
    Op(
        "radios_postMode",
        lambda a: a.radios.set_mode(2, "zigbee_hub"),
        "POST",
        "/api/v3/radios/2/mode",
        json={"mode": "zigbee_hub"},
    ),
    Op(
        "radios_postFlash",
        lambda a: a.radios.flash(
            1,
            "https://updates.smlight.tech/ncp.gbl",
            "coordinator",
            version=20250212,
            channel="release",
            baud=115200,
            erase_nvm=False,
        ),
        "POST",
        "/api/v3/radios/1/flash",
        json={
            "url": "https://updates.smlight.tech/ncp.gbl",
            "mode": "coordinator",
            "version": 20250212,
            "channel": "release",
            "baud": 115200,
            "eraseNvm": False,
        },
    ),
    Op(
        "radios_postFlashUpload",
        lambda a: a.radios.flash_upload(2, IMAGE, "thread_rcp", erase_nvm=True),
        "POST",
        "/api/v3/radios/2/flash/upload",
        query={"mode": "thread_rcp", "eraseNvm": "1"},
        data=IMAGE,
        content_type="application/octet-stream",
    ),
    Op(
        "radios_getRadioFlash",
        lambda a: a.radios.flash_state(),
        "GET",
        "/api/v3/radioflash",
    ),
    Op(
        "radios_getRadioTools",
        lambda a: a.radios.tools_state(),
        "GET",
        "/api/v3/radiotools",
    ),
    Op(
        "radios_postIeeeRead",
        lambda a: a.radios.ieee_read(1, "factory"),
        "POST",
        "/api/v3/radios/1/ieee/read",
        json={"which": "factory"},
    ),
    Op(
        "radios_postIeeeWrite",
        lambda a: a.radios.ieee_write(1, IEEE),
        "POST",
        "/api/v3/radios/1/ieee/write",
        json={"ieee": IEEE},
    ),
    Op(
        "radios_postEnergyScan",
        lambda a: a.radios.energy_scan(1),
        "POST",
        "/api/v3/radios/1/energy-scan",
    ),
    Op(
        "radios_getCrashDump",
        lambda a: a.radios.crash_dump(2),
        "GET",
        "/api/v3/radios/2/crash-dump",
    ),
    Op(
        "radios_postCrashTest",
        lambda a: a.radios.crash_test(2, 3),
        "POST",
        "/api/v3/radios/2/crash-test",
        json={"mode": 3},
    ),
    Op("radios_getAddons", lambda a: a.addons.get(), "GET", "/api/v3/addons"),
    Op(
        "radios_patchAddons",
        lambda a: a.addons.patch(slot="rf"),
        "PATCH",
        "/api/v3/addons",
        json={"slot": "rf"},
    ),
    # ---- Thread border router, remote router, USB ----
    Op("otbr_getOtbr", lambda a: a.otbr.get(), "GET", "/api/v3/otbr"),
    Op(
        "otbr_patchOtbr",
        lambda a: a.otbr.patch(logLevel=3, omrMode=1, omrPrefix="fd00:1::/64"),
        "PATCH",
        "/api/v3/otbr",
        json={"logLevel": 3, "omrMode": 1, "omrPrefix": "fd00:1::/64"},
    ),
    Op(
        "otbr_postThread",
        lambda a: a.otbr.thread(False),
        "POST",
        "/api/v3/otbr/thread",
        json={"run": False},
    ),
    Op("otbr_postReset", lambda a: a.otbr.reset(), "POST", "/api/v3/otbr/reset"),
    Op("otbr_getDataset", lambda a: a.otbr.dataset(), "GET", "/api/v3/otbr/dataset"),
    Op(
        "otbr_getDataset",
        lambda a: a.otbr.dataset(hex=True),
        "GET",
        "/api/v3/otbr/dataset",
        query={"format": "hex"},
    ),
    Op(
        "otbr_putDataset",
        lambda a: a.otbr.set_dataset(hex="0e080000000000010000"),
        "PUT",
        "/api/v3/otbr/dataset",
        json={"hex": "0e080000000000010000"},
    ),
    Op(
        "otbr_putDataset",
        lambda a: a.otbr.set_dataset(dataset={"Channel": 15, "PanId": 4660}),
        "PUT",
        "/api/v3/otbr/dataset",
        json={"dataset": {"Channel": 15, "PanId": 4660}},
    ),
    Op(
        "otbr_postCli",
        lambda a: a.otbr.cli("state"),
        "POST",
        "/api/v3/otbr/cli",
        json={"line": "state"},
    ),
    Op("otbr_getCli", lambda a: a.otbr.cli_output(), "GET", "/api/v3/otbrcli"),
    Op(
        "otbr_getRemoteRouter",
        lambda a: a.remoterouter.get(),
        "GET",
        "/api/v3/remoterouter",
    ),
    Op(
        "otbr_patchRemoteRouter",
        lambda a: a.remoterouter.patch(roleMain=False, ip="192.168.1.20"),
        "PATCH",
        "/api/v3/remoterouter",
        json={"roleMain": False, "ip": "192.168.1.20"},
    ),
    Op("usb_getUsb", lambda a: a.usb.get(), "GET", "/api/v3/usb"),
    Op(
        "usb_patchUsb",
        lambda a: a.usb.patch(enabled=True),
        "PATCH",
        "/api/v3/usb",
        json={"enabled": True},
    ),
    Op(
        "usb_postOpen",
        lambda a: a.usb.open(addr=1, idx=0, baud=115200, port=6639, check=True),
        "POST",
        "/api/v3/usb/open",
        json={"addr": 1, "idx": 0, "baud": 115200, "port": 6639, "check": True},
    ),
    Op(
        "usb_postClose",
        lambda a: a.usb.close(0),
        "POST",
        "/api/v3/usb/close",
        json={"slot": 0},
    ),
    Op(
        "usb_postBsl",
        lambda a: a.usb.bsl(1),
        "POST",
        "/api/v3/usb/bsl",
        json={"slot": 1},
    ),
    # ---- Zigbee Hub ----
    Op("zhb_getZhb", lambda a: a.zhb.get(), "GET", "/api/v3/zhb"),
    Op(
        "zhb_postPermitJoin",
        lambda a: a.zhb.permit_join(60, addr=0x1234),
        "POST",
        "/api/v3/zhb/permit-join",
        json={"time": 60, "addr": 0x1234},
    ),
    Op(
        "zhb_postInstallCode",
        lambda a: a.zhb.install_code("83FED3407A939723A5C639B26916D505C3B5", ieee=IEEE),
        "POST",
        "/api/v3/zhb/install-code",
        json={"code": "83FED3407A939723A5C639B26916D505C3B5", "ieee": IEEE},
    ),
    Op(
        "zhb_postNetworkReset",
        lambda a: a.zhb.network_reset(),
        "POST",
        "/api/v3/zhb/network/reset",
    ),
    Op(
        "zhb_postKeyRotate",
        lambda a: a.zhb.rotate_network_key(),
        "POST",
        "/api/v3/zhb/network/key",
        json={},
    ),
    Op(
        "zhb_postKeyRotate",
        lambda a: a.zhb.rotate_network_key("01" * 16),
        "POST",
        "/api/v3/zhb/network/key",
        json={"key": "01" * 16},
    ),
    Op(
        "zhb_getNetworkKey",
        lambda a: a.zhb.network_key(),
        "GET",
        "/api/v3/zhb/network/key",
    ),
    Op(
        "zhb_getNwkBackup",
        lambda a: a.zhb.network_backup(),
        "GET",
        "/api/v3/zhb/network/backup",
    ),
    Op(
        "zhb_deleteNwkBackup",
        lambda a: a.zhb.delete_network_backup(),
        "DELETE",
        "/api/v3/zhb/network/backup",
    ),
    Op("zhb_getDevices", lambda a: a.zhb.devices(), "GET", "/api/v3/zhbdevices"),
    Op("zhb_getDashboard", lambda a: a.zhb.dashboard(), "GET", "/api/v3/zhb/dashboard"),
    Op(
        "zhb_getConverters",
        lambda a: a.zhb.converters(),
        "GET",
        "/api/v3/zhb/converters",
    ),
    Op(
        "zhb_getDevice",
        lambda a: a.zhb.device(IEEE),
        "GET",
        f"/api/v3/zhb/devices/{IEEE}",
    ),
    Op(
        "zhb_patchDevice",
        lambda a: a.zhb.patch_device(IEEE, name="Kitchen / sink", zcn=65535),
        "PATCH",
        f"/api/v3/zhb/devices/{IEEE}",
        json={"name": "Kitchen / sink", "zcn": 65535},
    ),
    Op(
        "zhb_deleteDevice",
        lambda a: a.zhb.delete_device(IEEE),
        "DELETE",
        f"/api/v3/zhb/devices/{IEEE}",
    ),
    Op(
        "zhb_getEndpoints",
        lambda a: a.zhb.endpoints(IEEE),
        "GET",
        f"/api/v3/zhb/devices/{IEEE}/endpoints",
    ),
    Op(
        "zhb_getEntities",
        lambda a: a.zhb.entities(IEEE),
        "GET",
        f"/api/v3/zhb/devices/{IEEE}/entities",
    ),
    Op(
        "zhb_postBind",
        lambda a: a.zhb.bind(IEEE, ep=1, cl=6),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/bind",
        json={"ep": 1, "cl": 6},
    ),
    Op(
        "zhb_postReporting",
        lambda a: a.zhb.reporting(
            IEEE,
            ep=1,
            cl=0x0402,
            attr=0,
            min=10,
            max=300,
            change=0.5,
            change_mult=100,
            d_type=0x29,
        ),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/reporting",
        json={
            "ep": 1,
            "cl": 0x0402,
            "attr": 0,
            "min": 10,
            "max": 300,
            "change": 0.5,
            "changeMult": 100,
            "dType": 0x29,
        },
    ),
    Op(
        "zhb_postPoll",
        lambda a: a.zhb.poll(IEEE, ep=1, cl=6, attr=0, interval=60),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/poll",
        json={"ep": 1, "cl": 6, "attr": 0, "interval": 60},
    ),
    Op(
        "zhb_postRead",
        lambda a: a.zhb.read(IEEE, ep=1, cl=0, attr=5),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/read",
        json={"ep": 1, "cl": 0, "attr": 5},
    ),
    Op(
        "zhb_postWrite",
        lambda a: a.zhb.write(
            IEEE, ep=1, cl=0x0201, attr=0x0012, value=2150, d_type=0x29
        ),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/write",
        json={"ep": 1, "cl": 0x0201, "attr": 0x0012, "value": 2150, "dType": 0x29},
    ),
    Op(
        "zhb_postCommand",
        lambda a: a.zhb.command(IEEE, ep=1, cl=6, cmd=2),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/command",
        json={"ep": 1, "cl": 6, "cmd": 2},
    ),
    Op(
        "zhb_postConverterRefresh",
        lambda a: a.zhb.refresh_converter(IEEE),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/converter/refresh",
    ),
    Op(
        "zhb_postConverter",
        lambda a: a.zhb.install_converter(IEEE, b"ZCF\x01" + bytes(16)),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/converter",
        data=b"ZCF\x01" + bytes(16),
        content_type="application/octet-stream",
    ),
    Op(
        "zhb_postDiscoveryPurge",
        lambda a: a.zhb.purge_discovery(IEEE),
        "POST",
        f"/api/v3/zhb/devices/{IEEE}/discovery-purge",
    ),
    Op(
        "zhb_postAction",
        lambda a: a.zhb.action(f"slzb/cmd/{IEEE}/1/6/1", {"state": "ON"}),
        "POST",
        "/api/v3/zhb/action",
        json={"topic": f"slzb/cmd/{IEEE}/1/6/1", "payload": {"state": "ON"}},
    ),
    Op(
        "zhb_getValue",
        lambda a: a.zhb.value(f"slzb/data/{IEEE}/1/1026/0"),
        "GET",
        "/api/v3/zhb/value",
        query={"topic": f"slzb/data/{IEEE}/1/1026/0"},
    ),
    Op(
        "zhb_getHistory",
        lambda a: a.zhb.history(f"slzb/data/{IEEE}/1/1026/0"),
        "GET",
        "/api/v3/zhb/history",
        query={"topic": f"slzb/data/{IEEE}/1/1026/0"},
    ),
    Op("zhb_getGroups", lambda a: a.zhb.groups(), "GET", "/api/v3/zhbgroups"),
    Op(
        "zhb_postGroup",
        lambda a: a.zhb.create_group("Lights"),
        "POST",
        "/api/v3/zhb/groups",
        json={"name": "Lights"},
    ),
    Op(
        "zhb_patchGroup",
        lambda a: a.zhb.rename_group(3, "Hall"),
        "PATCH",
        "/api/v3/zhb/groups/3",
        json={"name": "Hall"},
    ),
    Op(
        "zhb_deleteGroup",
        lambda a: a.zhb.delete_group(3),
        "DELETE",
        "/api/v3/zhb/groups/3",
    ),
    Op(
        "zhb_postGroupMember",
        lambda a: a.zhb.group_member(3, ieee=IEEE, ep=1, add=True),
        "POST",
        "/api/v3/zhb/groups/3/members",
        json={"ieee": IEEE, "ep": 1, "add": True},
    ),
    Op(
        "zhb_postGroupCommand",
        lambda a: a.zhb.group_command(3, on="toggle"),
        "POST",
        "/api/v3/zhb/groups/3/command",
        json={"on": "toggle"},
    ),
    Op(
        "zhb_postGroupCommand",
        lambda a: a.zhb.group_command(3, on=False),
        "POST",
        "/api/v3/zhb/groups/3/command",
        json={"on": False},
    ),
    Op(
        "zhb_postGroupCommand",
        lambda a: a.zhb.group_command(3, level=128),
        "POST",
        "/api/v3/zhb/groups/3/command",
        json={"level": 128},
    ),
    Op("zhb_getMap", lambda a: a.zhb.map(), "GET", "/api/v3/zhbmap"),
    Op("zhb_postMapScan", lambda a: a.zhb.map_scan(), "POST", "/api/v3/zhb/map/scan"),
    Op("zhb_getSettings", lambda a: a.zhb.settings(), "GET", "/api/v3/zhbsettings"),
    Op(
        "zhb_patchSettings",
        lambda a: a.zhb.patch_settings({"network": {"channel": 25}}, dropBackup=True),
        "PATCH",
        "/api/v3/zhbsettings",
        json={"network": {"channel": 25}, "dropBackup": True},
    ),
    Op("zhb_getBackup", lambda a: a.zhb.backups(), "GET", "/api/v3/zhbbackup"),
    Op(
        "zhb_postBackupMake",
        lambda a: a.zhb.make_backup(),
        "POST",
        "/api/v3/zhb/backups",
    ),
    Op(
        "zhb_postBackupUpload",
        lambda a: a.zhb.upload_backup(BACKUP),
        "POST",
        "/api/v3/zhb/backups/upload",
        data=BACKUP,
        content_type="application/octet-stream",
    ),
    Op(
        "zhb_deleteBackupPending",
        lambda a: a.zhb.cancel_pending_backup(),
        "DELETE",
        "/api/v3/zhb/backups/pending",
    ),
    Op(
        "zhb_getBackupFile",
        lambda a: a.zhb.download_backup("zhb 2026-11-19.smbk"),
        "GET",
        "/api/v3/zhb/backups/zhb%202026-11-19.smbk",
    ),
    Op(
        "zhb_deleteBackupFile",
        lambda a: a.zhb.delete_backup("zhb_1.smbk"),
        "DELETE",
        "/api/v3/zhb/backups/zhb_1.smbk",
    ),
    Op(
        "zhb_postBackupRestore",
        lambda a: a.zhb.restore_backup("zhb_1.smbk"),
        "POST",
        "/api/v3/zhb/backups/zhb_1.smbk/restore",
    ),
    # ---- scripts, integrations, apps, AI ----
    Op("scripts_getScripts", lambda a: a.scripts.get(), "GET", "/api/v3/scripts"),
    Op(
        "scripts_postUi",
        lambda a: a.scripts.ui("prompt", status="ok", value="42"),
        "POST",
        "/api/v3/scripts/ui",
        json={"action": "prompt", "status": "ok", "value": "42"},
    ),
    Op(
        "scripts_getScript",
        lambda a: a.scripts.read("my script.be"),
        "GET",
        "/api/v3/scripts/my%20script.be",
    ),
    Op(
        "scripts_putScript",
        lambda a: a.scripts.write("blink.be", 'print("ünï")\n'),
        "PUT",
        "/api/v3/scripts/blink.be",
        data='print("ünï")\n'.encode(),
        content_type="text/plain; charset=utf-8",
    ),
    Op(
        "scripts_patchScript",
        lambda a: a.scripts.patch("blink.be", start=True),
        "PATCH",
        "/api/v3/scripts/blink.be",
        json={"start": True},
    ),
    Op(
        "scripts_deleteScript",
        lambda a: a.scripts.delete("blink.be"),
        "DELETE",
        "/api/v3/scripts/blink.be",
    ),
    Op(
        "scripts_postStart",
        lambda a: a.scripts.start("blink.be"),
        "POST",
        "/api/v3/scripts/blink.be/start",
    ),
    Op(
        "scripts_postStop",
        lambda a: a.scripts.stop("blink.be"),
        "POST",
        "/api/v3/scripts/blink.be/stop",
    ),
    Op(
        "integrations_getList",
        lambda a: a.integrations.get(),
        "GET",
        "/api/v3/integrations",
    ),
    Op(
        "integrations_getOne",
        lambda a: a.integrations.get_one("telegram"),
        "GET",
        "/api/v3/integrations/telegram",
    ),
    Op(
        "integrations_patchOne",
        lambda a: a.integrations.patch("telegram", {"chat_id": None}, enabled=True),
        "PATCH",
        "/api/v3/integrations/telegram",
        json={"chat_id": None, "enabled": True},
    ),
    Op(
        "integrations_deleteOne",
        lambda a: a.integrations.delete("telegram"),
        "DELETE",
        "/api/v3/integrations/telegram",
    ),
    Op("apps_getApps", lambda a: a.apps.get(), "GET", "/api/v3/apps"),
    Op(
        "apps_postInstall",
        lambda a: a.apps.install(ZIP),
        "POST",
        "/api/v3/apps/install",
        data=ZIP,
        content_type="application/octet-stream",
    ),
    Op(
        "apps_patchApp",
        lambda a: a.apps.patch("weather", boot=True, sidebar=False),
        "PATCH",
        "/api/v3/apps/weather",
        json={"boot": True, "sidebar": False},
    ),
    Op(
        "apps_deleteApp",
        lambda a: a.apps.delete("weather"),
        "DELETE",
        "/api/v3/apps/weather",
    ),
    Op(
        "apps_postStart",
        lambda a: a.apps.start("weather"),
        "POST",
        "/api/v3/apps/weather/start",
    ),
    Op(
        "apps_postStop",
        lambda a: a.apps.stop("weather"),
        "POST",
        "/api/v3/apps/weather/stop",
    ),
    Op(
        "apps_getLog",
        lambda a: a.apps.log("weather"),
        "GET",
        "/api/v3/apps/weather/log",
    ),
    Op(
        "apps_getReadme",
        lambda a: a.apps.readme("weather"),
        "GET",
        "/api/v3/apps/weather/readme",
    ),
    Op(
        "apps_postEvent",
        lambda a: a.apps.event("weather", "msg", '{"city":"Kyiv"}'),
        "POST",
        "/api/v3/apps/weather/event",
        json={"event": "msg", "data": '{"city":"Kyiv"}'},
    ),
    Op(
        "apps_postCall",
        lambda a: a.apps.call("weather"),
        "POST",
        "/api/v3/apps/weather/call",
    ),
    Op(
        "apps_getFiles",
        lambda a: a.apps.files("weather"),
        "GET",
        "/api/v3/apps/weather/files",
    ),
    Op(
        "apps_getFile",
        lambda a: a.apps.read_file("weather", "img/icon.svg"),
        "GET",
        "/api/v3/apps/weather/files/img/icon.svg",
    ),
    Op(
        "apps_putFile",
        lambda a: a.apps.write_file("weather", "data/my file.json", b"{}"),
        "PUT",
        "/api/v3/apps/weather/files/data/my%20file.json",
        data=b"{}",
        content_type="application/octet-stream",
    ),
    Op(
        "apps_deleteFile",
        lambda a: a.apps.delete_file("weather", "data/old.json"),
        "DELETE",
        "/api/v3/apps/weather/files/data/old.json",
    ),
    Op(
        "apps_getPageQuery",
        lambda a: a.apps.page_query("weather", "app.js"),
        "GET",
        "/beapp",
        query={"app": "weather", "file": "app.js"},
    ),
    Op(
        "apps_getPage",
        lambda a: a.apps.page("weather", "js/app.js"),
        "GET",
        "/beapp/weather/js/app.js",
    ),
    Op("ai_getAi", lambda a: a.ai.get(), "GET", "/api/v3/ai"),
    Op(
        "ai_patchAi",
        lambda a: a.ai.patch(model="claude-sonnet-5-5"),
        "PATCH",
        "/api/v3/ai",
        json={"model": "claude-sonnet-5-5"},
    ),
    Op(
        "ai_postChat",
        lambda a: a.ai.save_chat("Lights", [{"role": "user", "content": "hi"}], slot=1),
        "POST",
        "/api/v3/ai/chats",
        query={"slot": "1"},
        json={"title": "Lights", "messages": [{"role": "user", "content": "hi"}]},
    ),
    Op("ai_getChat", lambda a: a.ai.chat(0), "GET", "/api/v3/ai/chats/0"),
    Op("ai_deleteChat", lambda a: a.ai.delete_chat(2), "DELETE", "/api/v3/ai/chats/2"),
    Op(
        "ai_proxy_post",
        lambda a: a.ai.anthropic(
            "POST",
            "v1/messages",
            json={"model": "claude-sonnet-5-5", "max_tokens": 16, "messages": []},
        ),
        "POST",
        "/api/v3/ai/anthropic/v1/messages",
        json={"model": "claude-sonnet-5-5", "max_tokens": 16, "messages": []},
    ),
    Op(
        "ai_proxy_get",
        lambda a: a.ai.anthropic("GET", "v1/models", params={"limit": 5}),
        "GET",
        "/api/v3/ai/anthropic/v1/models",
        query={"limit": "5"},
    ),
    # ---- hardware ----
    Op("hw_getIr", lambda a: a.ir.get(), "GET", "/api/v3/ir"),
    Op(
        "hw_postIrSend",
        lambda a: a.ir.send_raw("b4590c21", freq=38),
        "POST",
        "/api/v3/ir/send",
        json={"raw": "b4590c21", "freq": 38},
    ),
    Op(
        "hw_postIrSend",
        lambda a: a.ir.send_code(proto=8, addr=0, cmd=22, repeats=1),
        "POST",
        "/api/v3/ir/send",
        json={"proto": 8, "addr": 0, "cmd": 22, "repeats": 1},
    ),
    Op("hw_getAudio", lambda a: a.audio.get(), "GET", "/api/v3/audio"),
    Op(
        "hw_postAudioPlay",
        lambda a: a.audio.play_url("https://radio.example/stream.mp3"),
        "POST",
        "/api/v3/audio/play",
        json={"url": "https://radio.example/stream.mp3"},
    ),
    Op(
        "hw_postAudioPlay",
        lambda a: a.audio.play_file("doorbell.mp3"),
        "POST",
        "/api/v3/audio/play",
        json={"file": "doorbell.mp3"},
    ),
    Op("hw_postAudioStop", lambda a: a.audio.stop(), "POST", "/api/v3/audio/stop"),
    Op(
        "hw_getAudioFile",
        lambda a: a.audio.download("Front door chime.mp3"),
        "GET",
        "/api/v3/audio/files/Front%20door%20chime.mp3",
    ),
    Op(
        "hw_postAudioFile",
        lambda a: a.audio.upload("bell.mp3", b"ID3\x04"),
        "POST",
        "/api/v3/audio/files/bell.mp3",
        data=b"ID3\x04",
        content_type="application/octet-stream",
    ),
    Op(
        "hw_deleteAudioFile",
        lambda a: a.audio.delete("bell.mp3"),
        "DELETE",
        "/api/v3/audio/files/bell.mp3",
    ),
    Op(
        "hw_postBuzzer",
        lambda a: a.audio.buzzer(preset=3),
        "POST",
        "/api/v3/audio/buzzer",
        json={"preset": 3},
    ),
    Op(
        "hw_postBuzzer",
        lambda a: a.audio.buzzer(rtttl="beep:d=4,o=5,b=100:c"),
        "POST",
        "/api/v3/audio/buzzer",
        json={"rtttl": "beep:d=4,o=5,b=100:c"},
    ),
    Op(
        "hw_postBuzzerStop",
        lambda a: a.audio.buzzer_stop(),
        "POST",
        "/api/v3/audio/buzzer/stop",
    ),
    Op("hw_getAmbilight", lambda a: a.ambilight.get(), "GET", "/api/v3/ambilight"),
    Op(
        "hw_patchAmbilight",
        lambda a: a.ambilight.patch(effect="fire", brightness=200),
        "PATCH",
        "/api/v3/ambilight",
        json={"effect": "fire", "brightness": 200},
    ),
    Op(
        "hw_postAmbilightPreview",
        lambda a: a.ambilight.preview(color="#ff0000"),
        "POST",
        "/api/v3/ambilight/preview",
        json={"color": "#ff0000"},
    ),
    Op(
        "hw_deleteAmbilightPreview",
        lambda a: a.ambilight.end_preview(),
        "DELETE",
        "/api/v3/ambilight/preview",
    ),
    Op("hw_getRf", lambda a: a.rf.get(), "GET", "/api/v3/rf"),
    Op(
        "hw_patchRf",
        lambda a: a.rf.patch(freq=433920000, filter={"rssiMin": -90}),
        "PATCH",
        "/api/v3/rf",
        json={"freq": 433920000, "filter": {"rssiMin": -90}},
    ),
    Op(
        "hw_postRfSend",
        lambda a: a.rf.send("350,1050,350,1050", repeats=3),
        "POST",
        "/api/v3/rf/send",
        json={"raw": "350,1050,350,1050", "repeats": 3},
    ),
    Op("hw_postRfClear", lambda a: a.rf.clear(), "POST", "/api/v3/rf/clear"),
    Op(
        "hw_getRfCmd",
        lambda a: a.rf.command("gate_open"),
        "GET",
        "/api/v3/rf/commands/gate_open",
    ),
    Op(
        "hw_putRfCmd",
        lambda a: a.rf.save_command("gate_open", raw="350,1050", freq=433920000),
        "PUT",
        "/api/v3/rf/commands/gate_open",
        json={"raw": "350,1050", "freq": 433920000},
    ),
    Op(
        "hw_putRfCmd",
        lambda a: a.rf.save_command("last_capture"),
        "PUT",
        "/api/v3/rf/commands/last_capture",
        json={},
    ),
    Op(
        "hw_deleteRfCmd",
        lambda a: a.rf.delete_command("gate_open"),
        "DELETE",
        "/api/v3/rf/commands/gate_open",
    ),
    Op(
        "hw_postRfCmdSend",
        lambda a: a.rf.send_command("gate_open", repeats=2),
        "POST",
        "/api/v3/rf/commands/gate_open/send",
        json={"repeats": 2},
    ),
    Op("hw_getBle", lambda a: a.ble.get(), "GET", "/api/v3/ble"),
    Op(
        "hw_patchBle",
        lambda a: a.ble.patch(scanInterval=100, scanWindow=50),
        "PATCH",
        "/api/v3/ble",
        json={"scanInterval": 100, "scanWindow": 50},
    ),
    Op("hw_getCan", lambda a: a.can.get(), "GET", "/api/v3/can"),
    Op(
        "hw_patchCan",
        lambda a: a.can.patch(bitrate=500000),
        "PATCH",
        "/api/v3/can",
        json={"bitrate": 500000},
    ),
    Op(
        "hw_postCanSend",
        lambda a: a.can.send(0x18DAF110, ext=True, data="0201050000000000"),
        "POST",
        "/api/v3/can/send",
        json={"id": 0x18DAF110, "ext": True, "data": "0201050000000000"},
    ),
    # ---- files, dev tools ----
    Op(
        "files_getList",
        lambda a: a.files.list("/be"),
        "GET",
        "/api/v3/files",
        query={"path": "/be"},
    ),
    Op("files_getList", lambda a: a.files.list(), "GET", "/api/v3/files", query={}),
    Op(
        "files_deleteFile",
        lambda a: a.files.delete("/be/old.be"),
        "DELETE",
        "/api/v3/files",
        query={"path": "/be/old.be"},
    ),
    Op(
        "files_getContent",
        lambda a: a.files.read("/be/app.be", download=True),
        "GET",
        "/api/v3/files/content",
        query={"path": "/be/app.be", "download": "1"},
    ),
    Op(
        "files_getContent",
        lambda a: a.files.read("/be/app.be"),
        "GET",
        "/api/v3/files/content",
        query={"path": "/be/app.be"},
    ),
    Op(
        "files_putContent",
        lambda a: a.files.write("/be/app.be", b"print(1)\n"),
        "PUT",
        "/api/v3/files/content",
        query={"path": "/be/app.be"},
        data=b"print(1)\n",
        content_type="application/octet-stream",
    ),
    Op(
        "files_postRename",
        lambda a: a.files.rename("/be/a.be", "/be/b.be"),
        "POST",
        "/api/v3/files/rename",
        json={"from": "/be/a.be", "to": "/be/b.be"},
    ),
    Op(
        "files_postMkdir",
        lambda a: a.files.mkdir("/be/lib"),
        "POST",
        "/api/v3/files/mkdir",
        json={"path": "/be/lib"},
    ),
    Op("devtools_getDevtools", lambda a: a.devtools.get(), "GET", "/api/v3/devtools"),
    Op(
        "devtools_patchDevtools",
        lambda a: a.devtools.patch(model=-1),
        "PATCH",
        "/api/v3/devtools",
        json={"model": -1},
    ),
    Op(
        "devtools_getTasks",
        lambda a: a.devtools.tasks(),
        "GET",
        "/api/v3/devtools/tasks",
    ),
    Op(
        "devtools_postWipeConfig",
        lambda a: a.devtools.wipe_config(),
        "POST",
        "/api/v3/devtools/wipe-config",
        json={},
    ),
    Op(
        "devtools_postWipeRadioInfo",
        lambda a: a.devtools.wipe_radio_info(),
        "POST",
        "/api/v3/devtools/wipe-radio-info",
        json={},
    ),
    Op(
        "devtools_postWipeDevConfig",
        lambda a: a.devtools.wipe_devconfig(),
        "POST",
        "/api/v3/devtools/wipe-devconfig",
        json={},
    ),
    Op(
        "devtools_postCrash",
        lambda a: a.devtools.crash(),
        "POST",
        "/api/v3/devtools/crash",
        json={},
    ),
    Op(
        "devtools_postUsbMode",
        lambda a: a.devtools.usb_mode(host=False),
        "POST",
        "/api/v3/devtools/usb/mode",
        json={"host": False},
    ),
    Op(
        "devtools_postUsbPower",
        lambda a: a.devtools.usb_power("auto"),
        "POST",
        "/api/v3/devtools/usb/power",
        json={"power": "auto"},
    ),
]

# operations whose client is not a request method: the WebSocket handshake (tests/test_v3_live.py)
ELSEWHERE = {"web_ws_handshake"}


def operations() -> dict[str, tuple[str, str]]:
    path = Path(__file__).parent / "fixtures" / "v3" / "operations.txt"
    ops: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        method, route, op_id = line.split()
        ops[op_id] = (method, route)
    return ops


def route_pattern(route: str) -> re.Pattern[str]:
    """``/api/v3/apps/{app}/files/{path}`` → a pattern of its concrete paths (``{path}``: the
    route's ``*``, several segments)."""
    parts = re.split(r"(\{[^}]+\})", route)
    regex = "".join(
        (".+" if p == "{path}" else "[^/]+") if p.startswith("{") else re.escape(p)
        for p in parts
    )
    return re.compile(f"^{regex}$")


def test_every_operation_has_a_call() -> None:
    ops = operations()
    covered = {op.id for op in OPS} | ELSEWHERE
    assert set(ops) - covered == set(), "operations without a client call"
    assert covered - set(ops) == set(), "calls of operations the firmware does not have"


@pytest.mark.parametrize("op", OPS, ids=lambda op: op.id)
def test_call_is_its_operation(op: Op) -> None:
    method, route = operations()[op.id]
    assert op.method == method
    assert route_pattern(route).match(op.path), f"{op.path} is not {route}"


@pytest.mark.parametrize("op", OPS, ids=lambda op: op.id)
async def test_operation_request(fake: FakeDevice, op: Op) -> None:
    fake.default = Answer(json={"ok": True, "needReboot": False})
    api = Api3(fake.host)
    try:
        result = await op.call(api)
    finally:
        await api.close(logout=False)
    seen = fake.seen[-1]
    assert (seen.method, seen.path) == (op.method, op.path)
    assert seen.query == (op.query or {})
    assert seen.headers["X-SLZB-UI"] == "1"
    if callable(op.json):
        assert op.json(seen.json)
    elif op.json is not NO_BODY:
        assert seen.headers["Content-Type"] == "application/json"
        assert seen.json == op.json
    elif op.data is not None:
        assert seen.body == op.data
        assert seen.headers["Content-Type"] == op.content_type
    else:  # no body (aiohttp marks an empty POST application/octet-stream)
        assert seen.body == b""
        assert seen.headers.get("Content-Type") in (None, "application/octet-stream")
    if isinstance(result, RawResponse):
        result = result.json()
    elif isinstance(result, str):
        result = json.loads(result)
    if callable(op.result):
        assert op.result(result)
    else:
        assert result == op.result
