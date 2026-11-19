"""The API v3 client: every resource of the device, the live link, and the methods of
:class:`pysmlight.web.Api2` on top of API v3 (``get_info``, ``get_sensors``, ``cmds``,
``fw_update``, ``set_toggle``, ...), so a client of :class:`Api2` moves by changing the class.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
from typing import Any, Self

from aiohttp import ClientSession
from awesomeversion import AwesomeVersion

from ..catalog import FirmwareCatalog, FwChannel, FwMode
from ..const import SEL_FW_CHANNEL, Commands, Pages
from ..exceptions import SmlightApiError, SmlightError
from ..models import AmbilightPayload, BuzzerPayload, Firmware, Info, IRPayload, Sensors
from ..web import CmdWrapper
from . import resources as r
from .compat import ambilight_to_v3, flash_body, info_from_v3, sensors_from_v3
from .live import LiveClient
from .transport import DEFAULT_TIMEOUT, UNSET, JsonObject, Transport

_LOGGER = logging.getLogger(__name__)

# API v2 action 4: the commands the firmware's API v2 layer runs (v2_http.cpp postCmd())
RADIO_COMMANDS: dict[Commands, str] = {
    Commands.CMD_ZB_ROUTER_RECON: "rejoin",
    Commands.CMD_ZB_RST: "restart",
    Commands.CMD_ZB_BSL: "bootloader",
}


async def detect_api_version(host: str, session: ClientSession) -> int:
    """3 when the device answers API v3 (``GET /api/v3/health``), else 2: an older firmware
    refuses the path or answers it with something else (a page, text). A device that does not
    answer at all raises :class:`pysmlight.exceptions.SmlightConnectionError`."""
    transport = Transport(host, session)
    try:
        resp = await transport.request("GET", "/api/v3/health", reauth=False)
    except SmlightApiError:
        return 2
    try:
        health = json.loads(resp.body)
    except ValueError:
        return 2
    return 3 if isinstance(health, dict) and isinstance(health.get("fw"), str) else 2


class ActionsV3:
    """:class:`pysmlight.web.ActionWrapper` on API v3: the payloads of API v2."""

    def __init__(self, api: Api3) -> None:
        self._api = api

    async def ambilight(self, payload: AmbilightPayload) -> bool:
        await self._api.ambilight.patch(ambilight_to_v3(payload))
        return True

    async def get_ir_code(self, payload: IRPayload | None = None) -> str | None:
        """The raw timings (hex) of the last IR code received (``payload``: what API v2 sent
        with the page request; API v3 needs nothing)."""
        last = (await self._api.ir.get()).get("last")
        return last.get("raw") if isinstance(last, dict) else None

    async def send_ir_code(self, payload: IRPayload) -> bool:
        if not payload.code:
            raise ValueError("IRPayload code is empty")
        await self._api.ir.send_raw(payload.code, freq=payload.freq)
        return True

    async def buzzer(self, payload: BuzzerPayload) -> bool:
        if not payload.code:
            raise ValueError("BuzzerPayload code is empty")
        await self._api.audio.buzzer(rtttl=payload.code)
        return True


class Api3:
    """A client of API v3.

    ``user`` / ``password``: the web sign-in (only needed with the web password set; signed in
    on first need and again when the session ended). ``session_token``: a session cookie kept
    from an earlier run (:attr:`session_token`), so a restart takes no new session slot.
    """

    def __init__(
        self,
        host: str,
        *,
        session: ClientSession | None = None,
        user: str | None = None,
        password: str | None = None,
        session_token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.transport = Transport(
            host, session, timeout=timeout, session_token=session_token
        )
        if user is not None and password is not None:
            self.transport.set_credentials(user, password)
        t = self.transport
        self.auth = r.Auth(t)
        self.system = r.System(t)
        self.general = r.General(t)
        self.ui = r.Ui(t)
        self.dashboard = r.Dashboard(t)
        self.time = r.Time(t)
        self.leds = r.Leds(t)
        self.security = r.Security(t)
        self.syslog = r.Syslog(t)
        self.logs = r.Logs(t)
        self.updates = r.Updates(t)
        self.ota = r.Ota(t)
        self.backup = r.Backup(t)
        self.whatsnew = r.WhatsNew(t)
        self.feedback = r.Feedback(t)
        self.network = r.Network(t)
        self.internet = r.Internet(t)
        self.ddns = r.Ddns(t)
        self.bridge = r.Bridge(t)
        self.portforward = r.PortForward(t)
        self.lte = r.Lte(t)
        self.sms = r.Sms(t)
        self.vpn = r.Vpn(t)
        self.mqtt = r.Mqtt(t)
        self.radios = r.Radios(t)
        self.addons = r.Addons(t)
        self.otbr = r.Otbr(t)
        self.remoterouter = r.RemoteRouter(t)
        self.usb = r.Usb(t)
        self.zhb = r.Zhb(t)
        self.scripts = r.Scripts(t)
        self.integrations = r.Integrations(t)
        self.apps = r.Apps(t)
        self.ai = r.Ai(t)
        self.ir = r.Ir(t)
        self.audio = r.Audio(t)
        self.ambilight = r.Ambilight(t)
        self.rf = r.Rf(t)
        self.ble = r.Ble(t)
        self.can = r.Can(t)
        self.files = r.Files(t)
        self.devtools = r.Devtools(t)
        self.legacy = r.Legacy(t)
        self.live = LiveClient(t)
        self.catalog = FirmwareCatalog(session=session)
        self.cmds = CmdWrapper(self.set_cmd)
        self.actions = ActionsV3(self)
        self.u_device: bool | None = None
        self.core_version: AwesomeVersion | None = None

    # ---- connection ----

    @property
    def host(self) -> str:
        return self.transport.host

    def set_host(self, host: str) -> None:
        """A new address of the device (DHCP); the live link uses it from its next connect."""
        self.transport.host = host

    @property
    def session(self) -> ClientSession:
        return self.transport.client_session()

    @property
    def session_token(self) -> str | None:
        """The session cookie of the sign-in (to keep it over restarts)."""
        return self.transport.session_token

    async def health(self) -> JsonObject:
        """``{"ok": True, "fw": "<version>"}`` (public)."""
        return await self.transport.json("GET", "/api/v3/health", reauth=False)

    async def close(self, *, logout: bool = True) -> None:
        """Stop the live link and close an own aiohttp session. ``logout``: end the device
        session this client signed in (the device keeps at most 6); ``False`` to keep a
        :attr:`session_token` for the next run."""
        await self.live.stop()
        if logout and self.transport.own_session and self.transport.session_token:
            try:
                await self.transport.logout()
            except (
                SmlightError
            ) as err:  # the device is gone: its session expires by itself
                _LOGGER.debug("Logout of %s failed: %s", self.host, err)
        await self.transport.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ---- sign-in (as Api2) ----

    async def authenticate(self, user: str, password: str) -> bool:
        """Sign in with these credentials (kept for a new sign-in later); raises
        :class:`pysmlight.exceptions.SmlightAuthError` when they are refused."""
        self.transport.set_credentials(user, password)
        return not await self.check_auth_needed(True)

    async def check_auth_needed(self, authenticate: bool = False) -> bool:
        """Whether a sign-in is needed; with ``authenticate`` the credentials are tried first."""
        state = await self.auth.get()
        needed = bool(state.get("enabled")) and not state.get("signedIn")
        credentials = self.transport.credentials
        if needed and authenticate and credentials is not None:
            await self.transport.login(*credentials)
            return False
        return needed

    # ---- Info / Sensors (as Api2) ----

    async def get_info(self) -> Info:
        """What ``/ha_info`` gives, of the v3 resources (:func:`compat.info_from_v3`)."""
        system = await self.system.get()
        flags = system.get("flags") or {}
        radios = await self.radios.get()
        network = await self.network.get()
        updates = await self.updates.get()
        ble = await self.ble.get() if flags.get("ble") else None
        addons = await self.addons.get() if flags.get("ult") else None
        lte = (
            await self.lte.get() if flags.get("lte") and not flags.get("ult") else None
        )
        info = info_from_v3(
            system, radios, network, updates, ble=ble, addons=addons, lte=lte
        )
        self.u_device = info.u_device
        if self.core_version is None and info.sw_version:
            self.core_version = AwesomeVersion(info.sw_version)
        return info

    async def get_sensors(self) -> Sensors:
        """What ``/ha_sensors`` gives, of the v3 resources (:func:`compat.sensors_from_v3`)."""
        system = await self.system.get()
        flags = system.get("flags") or {}
        return sensors_from_v3(
            system,
            await self.radios.get(),
            await self.network.get(),
            await self.leds.get(),
            await self.updates.get(),
            await self.vpn.get(),
            otbr=await self.otbr.get() if flags.get("otbr") else None,
            ble=await self.ble.get() if flags.get("ble") else None,
            ambilight=await self.ambilight.get() if flags.get("ult") else None,
            lte=await self.lte.get() if flags.get("ult") else None,
        )

    # ---- commands and settings (as Api2) ----

    async def set_cmd(self, cmd: Commands, extra: str | None = None) -> bool:
        """The commands of API v2 action 4: restart, radio restart / bootloader / rejoin
        (``extra`` ``"idx:<radio 0..2>"``)."""
        idx = 0
        if extra:
            key, value = extra.split(":")
            if key != "idx":
                raise ValueError(f"Unknown command argument: {extra}")
            idx = int(value)
        if cmd == Commands.CMD_ESP_RES:
            await self.system.reboot()
        elif cmd in RADIO_COMMANDS:
            await self.transport.json(
                "POST", f"/api/v3/radios/{idx + 1}/{RADIO_COMMANDS[cmd]}"
            )
        else:
            raise ValueError(
                f"{cmd.name} has no API v3 command (API v2 runs 0..3 only)"
            )
        return True

    async def fw_update(
        self, firmware: Firmware, idx: int = 0, *, erase_nvm: bool = True
    ) -> bool:
        """Flash a firmware of the update server's list: the core (``ESP``/``ESPs3``) or radio
        ``idx`` (0..2). ``erase_nvm`` as API v2 does it (on; only EFR32 chips erase)."""
        if firmware.link is None:
            raise ValueError("Firmware has no link")
        if firmware.mode == "ZB":
            radios = (await self.radios.get()).get("radios") or []
            current = next((x.get("mode") for x in radios if x.get("idx") == idx), None)
            body = flash_body(firmware, current)
            body["eraseNvm"] = erase_nvm
            await self.transport.json(
                "POST", f"/api/v3/radios/{idx + 1}/flash", json=body
            )
        else:
            await self.ota.from_url(firmware.link)
        return True

    async def set_toggle(self, page: Pages, toggle: str, value: bool) -> bool:
        """A switch of API v2 ``saveParams`` (pages 5, 7, 8, 32) on its v3 resource."""
        if page == Pages.API2_PAGE_SETTINGS_LED and toggle == "disableLeds":
            await self.leds.patch(disabled=value)
        elif page == Pages.API2_PAGE_SETTINGS_LED and toggle == "nightMode":
            await self.leds.patch(nightMode={"enabled": value})
        elif page == Pages.API2_PAGE_SETTINGS_OTA and toggle == "enabled":
            await self.updates.patch(autoRadio={"enabled": value})
        elif page == Pages.API2_PAGE_VPN and toggle == "enabled":
            # as API v2: "enabled" switches WireGuard; off only stops WireGuard, not Tailscale
            if value:
                await self.vpn.patch(type="wireguard")
            elif (await self.vpn.get()).get("type") == "wireguard":
                await self.vpn.patch(type="off")
        elif page == Pages.API2_PAGE_BLE and toggle == "bleEn":
            await self.ble.patch(enabled=value)
        elif page == Pages.API2_PAGE_BLE and toggle == "blePrxEn":
            await self.ble.patch(proxy=value)
        else:
            raise ValueError(f"No API v3 setting for {page.name} {toggle}")
        return True

    async def set_ble_proxy(self, enabled: bool) -> bool:
        """BLE and its proxy on / off; restarts the device when the change needs it."""
        answer = await self.ble.patch(enabled=enabled, proxy=enabled)
        if answer.get("needReboot"):
            await self.system.reboot()
        return True

    async def set_fw_channel(self, channel: int | FwChannel) -> bool:
        """The core firmware channel: 0 / ``any``, 1 / ``release``, 2 / ``dev``."""
        if isinstance(channel, str):
            if channel not in SEL_FW_CHANNEL.values():
                raise ValueError(f"Invalid firmware channel: {channel}")
            name = channel
        elif type(channel) is int and channel in SEL_FW_CHANNEL:
            name = SEL_FW_CHANNEL[channel]
        else:
            raise ValueError(f"Invalid firmware channel: {channel}")
        await self.updates.patch(channel=name)
        return True

    async def get_firmware_version(
        self,
        channel: FwChannel | None,
        *,
        device: str | None = None,
        mode: FwMode = "esp32",
        zb_type: int | None = None,
        idx: int = 0,
        hw: int | None = None,
    ) -> list[Firmware]:
        """The update server's firmware list (the same as :meth:`Api2.get_firmware_version`)."""
        self.catalog.session = self.session
        return await self.catalog.get_firmware_version(
            channel,
            device=device,
            mode=mode,
            zb_type=zb_type,
            idx=idx,
            hw=hw,
            u_device=self.u_device,
        )

    async def scan_wifi(
        self, callback: Callable[[JsonObject], None]
    ) -> Callable[[], None]:
        """Start a Wi-Fi scan; ``callback(result)`` with the v3 stream ``wifiscan``:
        ``{"networks": [...]}`` or ``{"error": "scan_failed"}``. Needs the live link up."""
        if not self.live.connected:
            raise SmlightError("The live link is not up: await live.start() first")

        def on_result(data: JsonObject, origin: str | None) -> None:
            callback(data)

        remove = self.live.subscribe("wifiscan", on_result)
        try:
            await self.network.wifi_scan()
        except SmlightError:
            remove()
            raise
        return remove

    async def raw(
        self, method: str, path: str, *, json: Any = UNSET, **kwargs: Any
    ) -> Any:
        """Any route by its path (``/api/v3/...``), the JSON answer."""
        return await self.transport.json(method, path, json=json, **kwargs)
