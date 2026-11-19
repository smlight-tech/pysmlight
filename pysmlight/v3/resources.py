"""The resources and commands of API v3, one class per area.

Every route of the firmware's route tables has a method here (``docs/design/web-api-v3.md``,
``web-api-v3.openapi.yaml``). Conventions of the API:

- ``get()`` answers the state of a resource (also its WebSocket name, :mod:`pysmlight.v3.live`).
- ``patch(...)`` of a settings resource sends only the fields given, in the device's own names
  (``leds.patch(nightMode={"enabled": True})``). The device checks the whole change first: one
  refused field changes nothing (422 with ``field``). The answer is
  ``{"ok": True, "needReboot": bool, "state": {...}}``.
- A command answers ``{"ok": True}``, often with the new state, or the result arrives later on
  the WebSocket (a Wi-Fi scan, an SMS job, a radio tool, a flash).
- Radios are numbered as in the web UI and the API: 1..3.
- A refusal raises :class:`pysmlight.exceptions.SmlightApiError` (``status``, ``code``,
  ``field``, ``data``); a route of a part the model lacks answers 404.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Literal

from .transport import UNSET, JsonObject, RawResponse, Transport, file_path, segment

RadioMode = Literal[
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
]


def _set(**fields: Any) -> JsonObject:
    """A body of the arguments given (``None``: not sent)."""
    return {k: v for k, v in fields.items() if v is not None}


def _changes(
    changes: Mapping[str, Any] | None, fields: Mapping[str, Any]
) -> JsonObject:
    # None is a value here (dashboard cards: null = the standard cards; an integration: null removes a field)
    return {**(changes or {}), **fields}


class Namespace:
    """An area of the API."""

    def __init__(self, transport: Transport) -> None:
        self._t = transport


class Resource(Namespace):
    """A resource: ``GET /api/v3/<name>``."""

    name: ClassVar[str]

    @property
    def path(self) -> str:
        return f"/api/v3/{self.name}"

    async def get(self) -> JsonObject:
        """The state of the resource."""
        return await self._t.json("GET", self.path)


class SettingsResource(Resource):
    """A resource whose settings change with ``PATCH``."""

    async def patch(
        self, changes: Mapping[str, Any] | None = None, /, **fields: Any
    ) -> JsonObject:
        """Change settings: only the fields given, in the API's names."""
        return await self._t.json("PATCH", self.path, json=_changes(changes, fields))


# ---------------- core and system ----------------


class Auth(Resource):
    """Web sign-in: ``{"enabled", "signedIn", "user"?}``."""

    name = "auth"

    async def challenge(self) -> JsonObject:
        """``{"realm", "qop", "nonce", "opaque"}`` (a nonce is good for one sign-in, 5 min)."""
        return await self._t.json("GET", "/api/v3/auth/challenge", reauth=False)

    async def login(self, user: str, password: str) -> None:
        """Sign in (Digest response, the password is not sent); keeps the session cookie."""
        await self._t.login(user, password)

    async def logout(self) -> None:
        """End the session: the device closes its WebSockets."""
        await self._t.logout()


class System(Resource):
    """Model, firmware, chip, flags (the model rules), uptime, memory, sessions."""

    name = "system"

    async def reboot(self) -> JsonObject:
        """Restart the device (after 0.8 s; every window gets ``system`` ``{"rebooting": true}``)."""
        return await self._t.json("POST", "/api/v3/system/reboot")

    async def crash_dump(self) -> RawResponse:
        """The core dump partition (404 ``no_coredump_partition``)."""
        return await self._t.request("GET", "/api/v3/system/crash-dump")


class General(SettingsResource):
    """``hostname``, ``analytics``; read-only ``tempOffset``, ``calibrating``."""

    name = "general"

    async def temp_calibration(self, room_temp: float) -> JsonObject:
        """Calibrate the temperature sensor at the next cold start (-20..60 °C)."""
        return await self._t.json(
            "POST", "/api/v3/general/temp-calibration", json={"roomTemp": room_temp}
        )


class Ui(SettingsResource):
    """Appearance of the web UI for every browser (public ``GET``)."""

    name = "ui"


class Dashboard(SettingsResource):
    """The cards of the web UI's dashboard: ``cards`` (ids in order) or ``None`` (standard)."""

    name = "dashboard"

    async def set_cards(self, cards: Sequence[str] | None) -> JsonObject:
        return await self.patch(cards=list(cards) if cards is not None else None)


class Time(SettingsResource):
    """``tz`` (POSIX), ``zone`` (IANA), ``ntp1``, ``ntp2``, ``use12h``; ``synced``, ``now``, ``offset``."""

    name = "time"


class Leds(SettingsResource):
    """``disabled``, ``off`` (groups), ``nightMode`` ``{"enabled", "start", "end"}``."""

    name = "leds"


class Security(SettingsResource):
    """Web password, socket / OTBR whitelists, AP password (secrets are write-only)."""

    name = "security"


class Syslog(SettingsResource):
    """``enabled``, ``server``, ``port``."""

    name = "syslog"


class Logs(Namespace):
    """The log buffer (new lines: WebSocket stream ``log``)."""

    async def text(self) -> str:
        return await self._t.text("GET", "/api/v3/logs")

    async def clear(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/logs/clear")


class Updates(SettingsResource):
    """``channel`` (core firmware list), ``autoRadio``; read-only ``lastCheck``."""

    name = "updates"

    async def checked(self, target: str) -> JsonObject:
        """Stamp a check just made: ``core``, ``radio1``, ``radio2``, ``radio3``."""
        return await self._t.json(
            "POST", "/api/v3/updates/checked", json={"target": target}
        )


class Ota(Resource):
    """Core firmware update: ``{"state", "source", "percent", "error"?, "code"?}`` (pushed live)."""

    name = "ota"

    async def from_url(self, url: str) -> JsonObject:
        """The device downloads and writes the image (409 ``update_running``)."""
        return await self._t.json("POST", "/api/v3/ota/url", json={"url": url})

    async def upload(self, image: bytes) -> JsonObject:
        """The image as the body, written while it arrives."""
        return await self._t.json("POST", "/api/v3/ota/upload", data=image)


class Backup(Namespace):
    """Every configuration file in one ``.smbk`` (it holds secrets)."""

    async def download(self) -> RawResponse:
        return await self._t.request("GET", "/api/v3/backup")

    async def restore(self, data: bytes) -> JsonObject:
        """Stored and applied by the next start (``needReboot``)."""
        return await self._t.json("POST", "/api/v3/backup/restore", data=data)


class WhatsNew(Resource):
    """``{"fw", "build", "seen"}``: the release notes of this firmware were shown."""

    name = "whatsnew"

    async def seen(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/whatsnew/seen")


class Feedback(Resource):
    """Feedback reports to SMLIGHT (the result: WebSocket stream ``feedback``)."""

    name = "feedback"

    async def send(
        self,
        type: Literal["bug", "idea", "translation", "feedback"],
        message: str,
        *,
        email: str | None = None,
        name: str | None = None,
    ) -> JsonObject:
        body = _set(type=type, message=message, email=email, name=name)
        return await self._t.json("POST", "/api/v3/feedback", json=body)


# ---------------- network ----------------


class Network(SettingsResource):
    """Connection mode, Ethernet / Wi-Fi settings and link state, mDNS."""

    name = "network"

    async def wifi_scan(self) -> JsonObject:
        """Start a scan; the result arrives on the WebSocket stream ``wifiscan``."""
        return await self._t.json("POST", "/api/v3/network/wifi/scan")


class Internet(Resource):
    """``{"state": "ok|none|checking|unknown", "ageS"?}``."""

    name = "internet"

    async def check(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/internet/check")


class Ddns(SettingsResource):
    """``enabled``, ``ipUrl``, ``updateUrl`` (secrets masked), ``interval``, ``status``."""

    name = "ddns"

    async def update(self) -> JsonObject:
        """An update at once (409 ``not_running``)."""
        return await self._t.json("POST", "/api/v3/ddns/update")


class Bridge(SettingsResource):
    """The Wi-Fi bridge (NAPT / transparent)."""

    name = "bridge"


class PortForward(Resource):
    """Port forwarding into the Wi-Fi bridge (S3)."""

    name = "portforward"

    async def put(self, rules: Sequence[Mapping[str, Any]]) -> JsonObject:
        """Replace every rule (applied at once)."""
        return await self._t.json("PUT", self.path, json={"rules": list(rules)})


class Lte(SettingsResource):
    """The 4G/LTE add-on: settings, the shared access point, ``status``."""

    name = "lte"

    async def restart(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/lte/restart")


class Sms(Resource):
    """SMS over the LTE modem; job results and new messages: WebSocket stream ``sms``."""

    name = "sms"

    async def refresh(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/sms/refresh")

    async def delete(self, index: int) -> JsonObject:
        return await self._t.json("POST", "/api/v3/sms/delete", json={"i": index})

    async def delete_all(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/sms/delete-all")

    async def send(self, number: str, text: str) -> JsonObject:
        return await self._t.json(
            "POST", "/api/v3/sms/send", json={"number": number, "text": text}
        )


class Vpn(SettingsResource):
    """WireGuard / Tailscale: ``type``, settings (keys write-only), ``status``."""

    name = "vpn"

    async def wireguard_keys(self) -> JsonObject:
        """A new key pair; the answer carries the new ``publicKey``."""
        return await self._t.json("POST", "/api/v3/vpn/wireguard/keys")


class Mqtt(SettingsResource):
    """The MQTT client: broker settings (``password`` write-only), ``connected``."""

    name = "mqtt"


# ---------------- radios ----------------


class Radios(Resource):
    """The radio chips: ``{"radios": [...], "sockets": {...}}``; radios numbered 1..3."""

    name = "radios"

    def _radio(self, radio: int, action: str = "") -> str:
        return f"/api/v3/radios/{segment(radio)}{action}"

    async def patch_sockets(self, *, use_packets: bool) -> JsonObject:
        """Every radio's socket in coordinator mode (starts with the device)."""
        return await self._t.json(
            "PATCH", self.path, json={"sockets": {"usePackets": use_packets}}
        )

    async def patch(
        self,
        radio: int,
        *,
        baud: int | None = None,
        port: int | None = None,
        hw_flow: bool | None = None,
    ) -> JsonObject:
        """The connection of a radio: serial speed, TCP port, RTS/CTS (start with the device)."""
        body = _set(baud=baud, port=port, hwFlow=hw_flow)
        return await self._t.json("PATCH", self._radio(radio), json=body)

    async def restart(self, radio: int) -> JsonObject:
        return await self._t.json("POST", self._radio(radio, "/restart"))

    async def bootloader(self, radio: int) -> JsonObject:
        return await self._t.json("POST", self._radio(radio, "/bootloader"))

    async def rejoin(self, radio: int) -> JsonObject:
        """A router reconnects (409 ``not_router``)."""
        return await self._t.json("POST", self._radio(radio, "/rejoin"))

    async def send_hex(self, radio: int, hex: str) -> JsonObject:
        """Raw bytes to the radio (``"FE 00 21 01 20"``, at most 255)."""
        return await self._t.json("POST", self._radio(radio, "/hex"), json={"hex": hex})

    async def set_mode(self, radio: int, mode: RadioMode) -> JsonObject:
        """A switch without other firmware (coordinator <-> zigbee_hub, thread_rcp <-> thread_br,
        a ZeroStack image's runtimes)."""
        return await self._t.json(
            "POST", self._radio(radio, "/mode"), json={"mode": mode}
        )

    async def flash(
        self,
        radio: int,
        url: str,
        mode: RadioMode,
        *,
        version: int | None = None,
        channel: Literal["release", "dev", "custom"] | None = None,
        baud: int | None = None,
        erase_nvm: bool | None = None,
    ) -> JsonObject:
        """The device downloads the image and flashes it; progress: ``radioflash``."""
        body = _set(
            url=url,
            mode=mode,
            version=version,
            channel=channel,
            baud=baud,
            eraseNvm=erase_nvm,
        )
        return await self._t.json("POST", self._radio(radio, "/flash"), json=body)

    async def flash_upload(
        self,
        radio: int,
        image: bytes,
        mode: RadioMode,
        *,
        erase_nvm: bool | None = None,
    ) -> JsonObject:
        """An image file as the body (at most 1.5 MB)."""
        return await self._t.json(
            "POST",
            self._radio(radio, "/flash/upload"),
            params={"mode": mode, "eraseNvm": erase_nvm},
            data=image,
        )

    async def flash_state(self) -> JsonObject:
        """``radioflash``: ``{"state", "idx", "percent", "error"?}``."""
        return await self._t.json("GET", "/api/v3/radioflash")

    async def tools_state(self) -> JsonObject:
        """``radiotools``: ``{"busy"}`` (results: WebSocket stream ``radiotools``)."""
        return await self._t.json("GET", "/api/v3/radiotools")

    async def ieee_read(
        self, radio: int, which: Literal["current", "factory"] = "current"
    ) -> JsonObject:
        return await self._t.json(
            "POST", self._radio(radio, "/ieee/read"), json={"which": which}
        )

    async def ieee_write(self, radio: int, ieee: str) -> JsonObject:
        """``"0x"`` + 16 hex digits; all zeros: the factory address again."""
        return await self._t.json(
            "POST", self._radio(radio, "/ieee/write"), json={"ieee": ieee}
        )

    async def energy_scan(self, radio: int) -> JsonObject:
        return await self._t.json("POST", self._radio(radio, "/energy-scan"))

    async def crash_dump(self, radio: int) -> RawResponse:
        """A TI radio's crash dump (header ``X-Crash-Dump-Valid``); none: 404 ``no_dump``
        with ``telemetry`` in the error's ``data``."""
        return await self._t.request("GET", self._radio(radio, "/crash-dump"))

    async def crash_test(self, radio: int, mode: Literal[1, 2, 3]) -> JsonObject:
        """Crash the radio on purpose (tests the crash dump)."""
        return await self._t.json(
            "POST", self._radio(radio, "/crash-test"), json={"mode": mode}
        )


class Addons(SettingsResource):
    """The Ultima's add-on slot: ``slot``, ``detected``, ``zwave``."""

    name = "addons"


class Otbr(SettingsResource):
    """The Thread border router (S3): state, settings, dataset, CLI."""

    name = "otbr"

    async def thread(self, run: bool) -> JsonObject:
        """Stop / start Thread (not saved)."""
        return await self._t.json("POST", "/api/v3/otbr/thread", json={"run": run})

    async def reset(self) -> JsonObject:
        """The node forgets its network."""
        return await self._t.json("POST", "/api/v3/otbr/reset")

    async def dataset(self, *, hex: bool = False) -> JsonObject:
        """The active dataset: ``{"dataset"}``, ``{"hex"}`` or ``{"none": True}``."""
        return await self._t.json(
            "GET", "/api/v3/otbr/dataset", params={"format": "hex"} if hex else None
        )

    async def set_dataset(
        self, *, hex: str | None = None, dataset: Mapping[str, Any] | None = None
    ) -> JsonObject:
        """Set as the pending dataset, then Thread on: give ``hex`` or ``dataset``."""
        if (hex is None) == (dataset is None):
            raise TypeError("set_dataset() takes either hex or dataset")
        body = {"hex": hex} if hex is not None else {"dataset": dict(dataset or {})}
        return await self._t.json("PUT", "/api/v3/otbr/dataset", json=body)

    async def cli(self, line: str) -> JsonObject:
        """A line to the OpenThread CLI; output: ``otbrcli``."""
        return await self._t.json("POST", "/api/v3/otbr/cli", json={"line": line})

    async def cli_output(self) -> JsonObject:
        """The whole output ring: ``{"text", "lost"}``."""
        return await self._t.json("GET", "/api/v3/otbrcli")


class RemoteRouter(SettingsResource):
    """The remote Zigbee router: ``roleMain``, ``ip``, ``status``."""

    name = "remoterouter"


class Usb(SettingsResource):
    """USB passthrough (S3, U models): ``enabled``, ports (``slots``), devices."""

    name = "usb"

    async def open(
        self,
        *,
        addr: int,
        idx: int,
        baud: int,
        port: int,
        flow: bool | None = None,
        check: bool | None = None,
    ) -> JsonObject:
        """Open a device on a port; ``check``: find the autoboot line state and the speed."""
        body = _set(addr=addr, idx=idx, baud=baud, port=port, flow=flow, check=check)
        return await self._t.json("POST", "/api/v3/usb/open", json=body)

    async def close(self, slot: int) -> JsonObject:
        return await self._t.json("POST", "/api/v3/usb/close", json={"slot": slot})

    async def bsl(self, slot: int) -> JsonObject:
        """The DTR/RTS bootloader sequence."""
        return await self._t.json("POST", "/api/v3/usb/bsl", json={"slot": slot})


# ---------------- Zigbee Hub ----------------


class Zhb(Resource):
    """The Zigbee Hub: ``zhb`` and the resources ``zhbdevices``, ``zhbgroups``, ``zhbmap``,
    ``zhbsettings``, ``zhbbackup``; live data on ``zhbvalues`` / ``zhbevents``."""

    name = "zhb"

    def _dev(self, ieee: str, action: str = "") -> str:
        return f"/api/v3/zhb/devices/{segment(ieee)}{action}"

    def _group(self, group: int, action: str = "") -> str:
        return f"/api/v3/zhb/groups/{segment(group)}{action}"

    def _backup(self, name: str, action: str = "") -> str:
        return f"/api/v3/zhb/backups/{segment(name)}{action}"

    # network

    async def permit_join(self, time: int, *, addr: int | None = None) -> JsonObject:
        """Open the network for ``time`` s (0 closes); ``addr``: through one router (0: the coordinator)."""
        return await self._t.json(
            "POST", "/api/v3/zhb/permit-join", json=_set(time=time, addr=addr)
        )

    async def install_code(self, code: str, *, ieee: str | None = None) -> JsonObject:
        return await self._t.json(
            "POST", "/api/v3/zhb/install-code", json=_set(code=code, ieee=ieee)
        )

    async def network_reset(self) -> JsonObject:
        """Delete the network; a new one forms at the next start (``needReboot``)."""
        return await self._t.json("POST", "/api/v3/zhb/network/reset")

    async def rotate_network_key(self, key: str | None = None) -> JsonObject:
        """A new network key (random, or ``key``: 32 hex); the result on ``zhbevents``."""
        return await self._t.json("POST", "/api/v3/zhb/network/key", json=_set(key=key))

    async def network_key(self) -> JsonObject:
        return await self._t.json("GET", "/api/v3/zhb/network/key")

    async def network_backup(self) -> JsonObject:
        """The open coordinator backup of the network (zigpy format)."""
        return await self._t.json("GET", "/api/v3/zhb/network/backup")

    async def delete_network_backup(self) -> JsonObject:
        return await self._t.json("DELETE", "/api/v3/zhb/network/backup")

    # devices

    async def devices(self) -> JsonObject:
        """``zhbdevices``: ``{"devices": {"<ieee>": {...}}}``."""
        return await self._t.json("GET", "/api/v3/zhbdevices")

    async def device(self, ieee: str) -> JsonObject:
        return await self._t.json("GET", self._dev(ieee))

    async def patch_device(
        self, ieee: str, *, name: str | None = None, zcn: int | None = None
    ) -> JsonObject:
        """Rename a device (also in Home Assistant) / choose its converter (65535: none)."""
        return await self._t.json(
            "PATCH", self._dev(ieee), json=_set(name=name, zcn=zcn)
        )

    async def delete_device(self, ieee: str) -> JsonObject:
        return await self._t.json("DELETE", self._dev(ieee))

    async def endpoints(self, ieee: str) -> JsonObject:
        return await self._t.json("GET", self._dev(ieee, "/endpoints"))

    async def entities(self, ieee: str) -> JsonObject:
        return await self._t.json("GET", self._dev(ieee, "/entities"))

    async def bind(self, ieee: str, *, ep: int, cl: int) -> JsonObject:
        """Queued until the device is awake: ``{"ok", "id", "sleepy"}``; result on ``zhbevents``."""
        return await self._t.json(
            "POST", self._dev(ieee, "/bind"), json={"ep": ep, "cl": cl}
        )

    async def reporting(
        self,
        ieee: str,
        *,
        ep: int,
        cl: int,
        attr: int,
        min: int,
        max: int,
        change: float,
        change_mult: float | None = None,
        d_type: int | None = None,
    ) -> JsonObject:
        body = _set(
            ep=ep,
            cl=cl,
            attr=attr,
            min=min,
            max=max,
            change=change,
            changeMult=change_mult,
            dType=d_type,
        )
        return await self._t.json("POST", self._dev(ieee, "/reporting"), json=body)

    async def poll(
        self, ieee: str, *, ep: int, cl: int, attr: int, interval: int
    ) -> JsonObject:
        """Poll an attribute every ``interval`` s (0 stops)."""
        body = {"ep": ep, "cl": cl, "attr": attr, "interval": interval}
        return await self._t.json("POST", self._dev(ieee, "/poll"), json=body)

    async def read(self, ieee: str, *, ep: int, cl: int, attr: int) -> JsonObject:
        """A ZCL read sent at once: ``{"ok", "id"}``; the value on ``zhbevents``."""
        body = {"ep": ep, "cl": cl, "attr": attr}
        return await self._t.json("POST", self._dev(ieee, "/read"), json=body)

    async def write(
        self,
        ieee: str,
        *,
        ep: int,
        cl: int,
        attr: int,
        value: str | int | float | bool,
        d_type: int | None = None,
    ) -> JsonObject:
        body = _set(ep=ep, cl=cl, attr=attr, value=value, dType=d_type)
        return await self._t.json("POST", self._dev(ieee, "/write"), json=body)

    async def command(
        self, ieee: str, *, ep: int, cl: int, cmd: int, payload: str | None = None
    ) -> JsonObject:
        """A ZCL command; ``payload`` in hex."""
        body = _set(ep=ep, cl=cl, cmd=cmd, payload=payload)
        return await self._t.json("POST", self._dev(ieee, "/command"), json=body)

    async def refresh_converter(self, ieee: str) -> JsonObject:
        """Ask the server for the device's converter again (S3; the result on ``zhbevents``)."""
        return await self._t.json("POST", self._dev(ieee, "/converter/refresh"))

    async def install_converter(self, ieee: str, fragment: bytes) -> JsonObject:
        """A ``.zcf`` converter fragment (at most 16 KB) → ``{"key"}``."""
        return await self._t.json("POST", self._dev(ieee, "/converter"), data=fragment)

    async def purge_discovery(self, ieee: str) -> JsonObject:
        """Delete the device's Home Assistant discovery configs from the broker."""
        return await self._t.json("POST", self._dev(ieee, "/discovery-purge"))

    async def converters(self) -> JsonObject:
        return await self._t.json("GET", "/api/v3/zhb/converters")

    # dashboard

    async def dashboard(self) -> JsonObject:
        """Every device with its HA discovery entities and current values."""
        return await self._t.json("GET", "/api/v3/zhb/dashboard")

    async def action(self, topic: str, payload: Any) -> JsonObject:
        """A command of the dashboard: a cmd / write / read / gcmd topic of the discovery."""
        return await self._t.json(
            "POST", "/api/v3/zhb/action", json={"topic": topic, "payload": payload}
        )

    async def value(self, topic: str) -> JsonObject:
        return await self._t.json("GET", "/api/v3/zhb/value", params={"topic": topic})

    async def history(self, topic: str) -> JsonObject:
        """24 h of 5-minute min / max of a numeric sensor (S3)."""
        return await self._t.json("GET", "/api/v3/zhb/history", params={"topic": topic})

    # groups

    async def groups(self) -> JsonObject:
        """``zhbgroups``."""
        return await self._t.json("GET", "/api/v3/zhbgroups")

    async def create_group(self, name: str) -> JsonObject:
        """→ ``{"id"}``."""
        return await self._t.json("POST", "/api/v3/zhb/groups", json={"name": name})

    async def rename_group(self, group: int, name: str) -> JsonObject:
        return await self._t.json("PATCH", self._group(group), json={"name": name})

    async def delete_group(self, group: int) -> JsonObject:
        return await self._t.json("DELETE", self._group(group))

    async def group_member(
        self, group: int, *, ieee: str, ep: int, add: bool
    ) -> JsonObject:
        body = {"ieee": ieee, "ep": ep, "add": add}
        return await self._t.json("POST", self._group(group, "/members"), json=body)

    async def group_command(
        self,
        group: int,
        *,
        on: bool | Literal["toggle"] | None = None,
        level: int | None = None,
    ) -> JsonObject:
        """Switch a group (``on``) or dim it (``level`` 1..254)."""
        if (on is None) == (level is None):
            raise TypeError("group_command() takes either on or level")
        body = {"on": on} if on is not None else {"level": level}
        return await self._t.json("POST", self._group(group, "/command"), json=body)

    # network map

    async def map(self) -> JsonObject:
        """``zhbmap``: the last scan's nodes and links."""
        return await self._t.json("GET", "/api/v3/zhbmap")

    async def map_scan(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/zhb/map/scan")

    # settings

    async def settings(self) -> JsonObject:
        """``zhbsettings``: network, converters, availability, debug, MQTT."""
        return await self._t.json("GET", "/api/v3/zhbsettings")

    async def patch_settings(
        self, changes: Mapping[str, Any] | None = None, /, **fields: Any
    ) -> JsonObject:
        return await self._t.json(
            "PATCH", "/api/v3/zhbsettings", json=_changes(changes, fields)
        )

    # backups

    async def backups(self) -> JsonObject:
        """``zhbbackup``: the files, a pending restore."""
        return await self._t.json("GET", "/api/v3/zhbbackup")

    async def make_backup(self) -> JsonObject:
        """Made in a task; the result on ``zhbevents`` ``backup``."""
        return await self._t.json("POST", "/api/v3/zhb/backups")

    async def upload_backup(self, data: bytes) -> JsonObject:
        """A ``.smbk`` as the body: restored at the next start."""
        return await self._t.json("POST", "/api/v3/zhb/backups/upload", data=data)

    async def cancel_pending_backup(self) -> JsonObject:
        """Take back the backup waiting for its restore."""
        return await self._t.json("DELETE", "/api/v3/zhb/backups/pending")

    async def download_backup(self, name: str) -> RawResponse:
        return await self._t.request("GET", self._backup(name))

    async def delete_backup(self, name: str) -> JsonObject:
        return await self._t.json("DELETE", self._backup(name))

    async def restore_backup(self, name: str) -> JsonObject:
        """The file waits for the next start (409 ``pending`` while one waits)."""
        return await self._t.json("POST", self._backup(name, "/restore"))


# ---------------- scripts, integrations, apps, AI ----------------


class Scripts(Resource):
    """Berry scripts: ``{"scripts": {"<name>": {"state", "start", "size", "error"?}}, "max", "loaded"}``."""

    name = "scripts"

    def _script(self, name: str, action: str = "") -> str:
        return f"/api/v3/scripts/{segment(name)}{action}"

    async def read(self, name: str) -> str:
        return await self._t.text("GET", self._script(name))

    async def write(self, name: str, text: str) -> JsonObject:
        """Create or replace a script (at most 64 KB)."""
        return await self._t.json(
            "PUT",
            self._script(name),
            data=text.encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

    async def patch(self, name: str, *, start: bool) -> JsonObject:
        """Start the script at boot (its ``#META`` line)."""
        return await self._t.json("PATCH", self._script(name), json={"start": start})

    async def delete(self, name: str) -> JsonObject:
        return await self._t.json("DELETE", self._script(name))

    async def start(self, name: str) -> JsonObject:
        return await self._t.json("POST", self._script(name, "/start"))

    async def stop(self, name: str) -> JsonObject:
        return await self._t.json("POST", self._script(name, "/stop"))

    async def ui(
        self,
        action: Literal["status", "message", "prompt"],
        *,
        status: str | None = None,
        value: str | None = None,
    ) -> JsonObject:
        """The answer to a script's dialog (WebSocket stream ``scriptui``)."""
        body = _set(action=action, status=status, value=value)
        return await self._t.json("POST", "/api/v3/scripts/ui", json=body)


class Integrations(Resource):
    """Script integrations (S3): ``{"rev", "integrations": {"<id>": config}}``."""

    name = "integrations"

    def _one(self, id: str) -> str:
        return f"/api/v3/integrations/{segment(id)}"

    async def get_one(self, id: str) -> JsonObject:
        return await self._t.json("GET", self._one(id))

    async def patch(
        self, id: str, changes: Mapping[str, Any] | None = None, /, **fields: Any
    ) -> JsonObject:
        """A JSON merge patch: a field ``None`` is removed, one not sent is kept."""
        return await self._t.json(
            "PATCH", self._one(id), json=_changes(changes, fields)
        )

    async def delete(self, id: str) -> JsonObject:
        """Remove the config with its secrets."""
        return await self._t.json("DELETE", self._one(id))


class Apps(Resource):
    """Berry apps (S3): the list, install, options, backend, files; install progress: ``appevents``."""

    name = "apps"

    def _app(self, app: str, action: str = "") -> str:
        return f"/api/v3/apps/{segment(app)}{action}"

    async def install(self, archive: bytes) -> JsonObject:
        """An app zip (stored entries only, at most 500000 bytes)."""
        return await self._t.json("POST", "/api/v3/apps/install", data=archive)

    async def patch(
        self,
        app: str,
        *,
        boot: bool | None = None,
        restart: bool | None = None,
        sidebar: bool | None = None,
    ) -> JsonObject:
        body = _set(boot=boot, restart=restart, sidebar=sidebar)
        return await self._t.json("PATCH", self._app(app), json=body)

    async def delete(self, app: str) -> JsonObject:
        return await self._t.json("DELETE", self._app(app))

    async def start(self, app: str) -> JsonObject:
        return await self._t.json("POST", self._app(app, "/start"))

    async def stop(self, app: str) -> JsonObject:
        return await self._t.json("POST", self._app(app, "/stop"))

    async def log(self, app: str) -> str:
        return await self._t.text("GET", self._app(app, "/log"))

    async def readme(self, app: str) -> str:
        return await self._t.text("GET", self._app(app, "/readme"))

    async def event(
        self,
        app: str,
        event: Literal["open", "close", "msg"],
        data: str | None = None,
    ) -> JsonObject:
        """To the backend: ``{"ok", "delivered"}``."""
        body = _set(event=event, data=data)
        return await self._t.json("POST", self._app(app, "/event"), json=body)

    async def call(self, app: str, body: Any = UNSET) -> JsonObject:
        """``BeApp.call()`` of the old SDK: the device answers 501 ``not_supported``."""
        return await self._t.json("POST", self._app(app, "/call"), json=body)

    async def files(self, app: str) -> JsonObject:
        """``{"files": [{"path", "size"}]}``."""
        return await self._t.json("GET", self._app(app, "/files"))

    async def read_file(self, app: str, path: str) -> RawResponse:
        return await self._t.request("GET", self._app(app, f"/files/{file_path(path)}"))

    async def write_file(self, app: str, path: str, data: bytes) -> JsonObject:
        return await self._t.json(
            "PUT", self._app(app, f"/files/{file_path(path)}"), data=data
        )

    async def delete_file(self, app: str, path: str) -> JsonObject:
        return await self._t.json("DELETE", self._app(app, f"/files/{file_path(path)}"))

    async def page(self, app: str, path: str = "ui.html") -> RawResponse:
        """A file of the app's page: ``/beapp/<app>/<path>``."""
        return await self._t.request("GET", f"/beapp/{segment(app)}/{file_path(path)}")

    async def page_query(self, app: str, file: str | None = None) -> RawResponse:
        """The same in the old form: ``/beapp?app=&file=``."""
        return await self._t.request("GET", "/beapp", params=_set(app=app, file=file))


class Ai(SettingsResource):
    """The AI assistant (S3): ``model``, ``apiKey`` (write-only), chats, the Anthropic proxy."""

    name = "ai"

    async def save_chat(
        self,
        title: str,
        messages: Sequence[Any],
        *,
        date: str | None = None,
        slot: int | None = None,
    ) -> JsonObject:
        """Save a chat as the newest (the oldest of 3 goes), or replace ``slot``."""
        body = _set(title=title, date=date, messages=list(messages))
        return await self._t.json(
            "POST", "/api/v3/ai/chats", params=_set(slot=slot), json=body
        )

    async def chat(self, idx: int) -> JsonObject:
        return await self._t.json("GET", f"/api/v3/ai/chats/{segment(idx)}")

    async def delete_chat(self, idx: int) -> JsonObject:
        return await self._t.json("DELETE", f"/api/v3/ai/chats/{segment(idx)}")

    async def anthropic(
        self,
        method: Literal["GET", "POST"],
        path: str,
        *,
        json: Any = UNSET,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        """The Anthropic API through the device (it adds the key): ``path`` such as
        ``v1/messages``. The answer keeps the upstream status and body (no exception)."""
        return await self._t.send(
            method,
            f"/api/v3/ai/anthropic/{file_path(path)}",
            json=json,
            params=params,
            headers=headers,
        )


# ---------------- hardware ----------------


class Ir(Resource):
    """The IR remote (Ultima): ``{"last": {"raw", "proto", "addr", "cmd", "seq"} | None}``."""

    name = "ir"

    async def send_raw(self, raw: str, *, freq: int | None = None) -> JsonObject:
        """Raw timings in hex (50 µs ticks, mark first); ``freq`` in kHz (20..100)."""
        return await self._t.json(
            "POST", "/api/v3/ir/send", json=_set(raw=raw, freq=freq)
        )

    async def send_code(
        self, *, proto: int, addr: int, cmd: int, repeats: int | None = None
    ) -> JsonObject:
        """A code of a protocol (IRremote ``decode_type_t``)."""
        body = _set(proto=proto, addr=addr, cmd=cmd, repeats=repeats)
        return await self._t.json("POST", "/api/v3/ir/send", json=body)


class Audio(Resource):
    """MP3 player, MP3 files and buzzer (Ultima)."""

    name = "audio"

    def _file(self, name: str) -> str:
        return f"/api/v3/audio/files/{segment(name)}"

    async def play_url(self, url: str) -> JsonObject:
        return await self._t.json("POST", "/api/v3/audio/play", json={"url": url})

    async def play_file(self, name: str) -> JsonObject:
        return await self._t.json("POST", "/api/v3/audio/play", json={"file": name})

    async def stop(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/audio/stop")

    async def download(self, name: str) -> RawResponse:
        return await self._t.request("GET", self._file(name))

    async def upload(self, name: str, data: bytes) -> JsonObject:
        """A new file of ``/mp3`` (``.mp3``, at most 400 KB)."""
        return await self._t.json("POST", self._file(name), data=data)

    async def delete(self, name: str) -> JsonObject:
        return await self._t.json("DELETE", self._file(name))

    async def buzzer(
        self, *, preset: int | None = None, rtttl: str | None = None
    ) -> JsonObject:
        """Play a preset (0..14, ``audio.presets``) or an RTTTL melody."""
        if (preset is None) == (rtttl is None):
            raise TypeError("buzzer() takes either preset or rtttl")
        body = {"preset": preset} if preset is not None else {"rtttl": rtttl}
        return await self._t.json("POST", "/api/v3/audio/buzzer", json=body)

    async def buzzer_stop(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/audio/buzzer/stop")


class Ambilight(SettingsResource):
    """The Ultima's LED ring: ``effect``, ``color``, ``color2``, ``brightness``, ``interval`` (ms), ``direction``."""

    name = "ambilight"

    async def preview(
        self, changes: Mapping[str, Any] | None = None, /, **fields: Any
    ) -> JsonObject:
        """Show on the strip without saving (ends by itself after 10 s)."""
        return await self._t.json(
            "POST", "/api/v3/ambilight/preview", json=_changes(changes, fields)
        )

    async def end_preview(self) -> JsonObject:
        return await self._t.json("DELETE", "/api/v3/ambilight/preview")


class Rf(SettingsResource):
    """The RF transceiver add-on (Ultima): settings, captures, saved commands."""

    name = "rf"

    def _cmd(self, name: str, action: str = "") -> str:
        return f"/api/v3/rf/commands/{segment(name)}{action}"

    async def send(
        self, raw: str, *, freq: int | None = None, repeats: int | None = None
    ) -> JsonObject:
        """Pulse durations in µs, carrier on / off alternating."""
        body = _set(raw=raw, freq=freq, repeats=repeats)
        return await self._t.json("POST", "/api/v3/rf/send", json=body)

    async def clear(self) -> JsonObject:
        """Forget the last capture."""
        return await self._t.json("POST", "/api/v3/rf/clear")

    async def command(self, name: str) -> JsonObject:
        return await self._t.json("GET", self._cmd(name))

    async def save_command(
        self, name: str, *, raw: str | None = None, freq: int | None = None
    ) -> JsonObject:
        """Save ``raw`` (without it: the last capture with its frequency)."""
        return await self._t.json("PUT", self._cmd(name), json=_set(raw=raw, freq=freq))

    async def delete_command(self, name: str) -> JsonObject:
        return await self._t.json("DELETE", self._cmd(name))

    async def send_command(
        self, name: str, *, repeats: int | None = None
    ) -> JsonObject:
        return await self._t.json(
            "POST", self._cmd(name, "/send"), json=_set(repeats=repeats)
        )


class Ble(SettingsResource):
    """BLE scanner / Home Assistant proxy (S3): ``enabled``, ``proxy``, scan timing, ``status``."""

    name = "ble"


class Can(SettingsResource):
    """The CAN bus (SLZB-OBD2MQTT): ``bitrate``, ``state``, counters; frames on the WebSocket."""

    name = "can"

    async def send(
        self, id: int, *, ext: bool | None = None, data: str | None = None
    ) -> JsonObject:
        """A frame: ``id``, extended id, ``data`` in hex (0..8 bytes)."""
        return await self._t.json(
            "POST", "/api/v3/can/send", json=_set(id=id, ext=ext, data=data)
        )


# ---------------- files, dev tools ----------------


class Files(Namespace):
    """The whole file system (paths absolute: ``/be/app.be``)."""

    async def list(self, path: str | None = None) -> JsonObject:
        """``{"path", "entries", "fs"}`` of a folder (default ``/``)."""
        return await self._t.json("GET", "/api/v3/files", params=_set(path=path))

    async def delete(self, path: str) -> JsonObject:
        """A file, or a folder with everything in it."""
        return await self._t.json("DELETE", "/api/v3/files", params={"path": path})

    async def read(self, path: str, *, download: bool = False) -> RawResponse:
        return await self._t.request(
            "GET",
            "/api/v3/files/content",
            params={"path": path, "download": True if download else None},
        )

    async def write(self, path: str, data: bytes) -> JsonObject:
        """The whole file (parent folders made)."""
        return await self._t.json(
            "PUT", "/api/v3/files/content", params={"path": path}, data=data
        )

    async def rename(self, source: str, target: str) -> JsonObject:
        return await self._t.json(
            "POST", "/api/v3/files/rename", json={"from": source, "to": target}
        )

    async def mkdir(self, path: str) -> JsonObject:
        return await self._t.json("POST", "/api/v3/files/mkdir", json={"path": path})


class Devtools(SettingsResource):
    """Dev tools: model override, GPIO, USB pins; commands need a JSON body (415 otherwise)."""

    name = "devtools"

    async def tasks(self) -> JsonObject:
        """The FreeRTOS tasks with stack and CPU use since the previous call."""
        return await self._t.json("GET", "/api/v3/devtools/tasks")

    async def wipe_config(self) -> JsonObject:
        """Remove every configuration file, then restart."""
        return await self._t.json("POST", "/api/v3/devtools/wipe-config", json={})

    async def wipe_radio_info(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/devtools/wipe-radio-info", json={})

    async def wipe_devconfig(self) -> JsonObject:
        return await self._t.json("POST", "/api/v3/devtools/wipe-devconfig", json={})

    async def crash(self) -> JsonObject:
        """Crash the device on purpose (tests the crash dump)."""
        return await self._t.json("POST", "/api/v3/devtools/crash", json={})

    async def usb_mode(self, *, host: bool) -> JsonObject:
        return await self._t.json(
            "POST", "/api/v3/devtools/usb/mode", json={"host": host}
        )

    async def usb_power(self, power: Literal["on", "off", "auto"]) -> JsonObject:
        return await self._t.json(
            "POST", "/api/v3/devtools/usb/power", json={"power": power}
        )


class Legacy(Namespace):
    """Paths outside ``/api/v3`` the firmware keeps."""

    async def webhook(
        self,
        method: Literal["GET", "POST"] = "GET",
        *,
        params: Mapping[str, Any] | None = None,
        data: bytes | str | None = None,
        content_type: str | None = None,
    ) -> RawResponse:
        """``/script/webhook`` (Berry ``WEBSERVER``, public): 204 when no script answers."""
        return await self._t.request(
            method,
            "/script/webhook",
            params=params,
            data=data,
            content_type=content_type,
        )

    async def metrics(self) -> str:
        """Prometheus text."""
        return await self._t.text("GET", "/metrics")

    async def config(self) -> JsonObject:
        """The main configuration file."""
        return await self._t.json("GET", "/config")

    async def crash_dump(self) -> RawResponse:
        """The old address of :meth:`System.crash_dump` (a redirect to it)."""
        return await self._t.request("GET", "/crash_dump")

    async def debug_ipv6(self, *, clear: bool = False) -> str:
        """IPv6 diagnostics of firmware built with the OTBR debug support."""
        return await self._t.text(
            "GET", "/debug/ipv6", params={"clear": True if clear else None}
        )
