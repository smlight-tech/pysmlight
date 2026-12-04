from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import json
import re
import time
from typing import Any, Literal, Self

from aiohttp import ClientSession
from aiohttp.client_exceptions import ClientConnectionError

from .const import FW_URL, SEL_FW_CHANNEL, Devices, FwChannel
from .exceptions import SmlightCatalogError, SmlightConnectionError
from .models import Firmware, Radio

FwMode = Literal["esp32", "zigbee"]

# Seconds the radio firmware lists of a device are kept: the update server answers every radio of a device in one
# request (v3), so the per radio calls of one update cycle ask it once
ZB_LISTS_TTL = 60.0

FAMILY_STD = 0
FAMILY_ZERO_STACK = 1

_REV = re.compile(r"^\d{8}$")
# what the update server takes of a semver: no "+build" (it says nothing about the order, and "+" is no URL character)
_SEMVER = re.compile(r"^[0-9A-Za-z.-]+$")


@dataclass(frozen=True)
class ZbRadioVersion:
    """What one radio runs, for FirmwareCatalog.get_zigbee_updates()."""

    idx: int  # the radio's index (chip_index): 0 main, 1 second, 2 Ultima add-on slot
    zb_type: int  # its mode (zb_type): the firmware type asked for
    rev: str | int | None = None  # its firmware date YYYYMMDD, None unknown
    semver: str | None = None  # its firmware's semver (ZeroStack), None unknown
    # runs a ZeroStack image; None unknown (API v2 does not say)
    zerostack: bool | None = None

    @classmethod
    def from_radio(cls, radio: Radio) -> ZbRadioVersion:
        """The radio of an Info (info.radios[n]); its index and mode must be known."""
        if radio.chip_index is None or radio.zb_type is None:
            raise SmlightCatalogError(
                f"Radio without chip_index / zb_type: {radio.chip_index} / {radio.zb_type}"
            )
        return cls(idx=radio.chip_index, zb_type=radio.zb_type, rev=radio.zb_version)

    def slot(self, allow_zerostack: bool = True) -> str:
        """radio<idx> of a request v3: <families>:<type>:<version>[:<rev>].

        The version is the semver (without "v" and the build part) and the rev, or the rev; a rev that is no date
        (-1: unknown or custom firmware) and no semver leave it empty, which the server answers with the newest
        firmware - what the update server always did for an unknown version.
        """
        if self.zerostack:
            families = str(FAMILY_ZERO_STACK)
        elif allow_zerostack:
            # its own firmware or a newer ZeroStack image (the planned move to ZeroStack); a ZeroStack radio whose
            # API does not say so gets the same: by date no standard firmware is newer than its image
            families = f"{FAMILY_STD},{FAMILY_ZERO_STACK}"
        else:
            families = str(FAMILY_STD)
        # a border router runs Thread RCP firmware
        zb_type = 2 if self.zb_type == 8 else self.zb_type
        rev = (
            str(self.rev)
            if self.rev is not None and _REV.match(str(self.rev))
            else None
        )
        semver = (self.semver or "").removeprefix("v").split("+", 1)[0]
        if semver and _SEMVER.match(semver):
            return f"{families}:{zb_type}:{semver}" + (f":{rev}" if rev else "")
        return f"{families}:{zb_type}:{rev or ''}"


class FirmwareCatalog:
    """Firmware catalog for SMLIGHT devices."""

    def __init__(
        self,
        session: ClientSession | None = None,
        base_url: str = FW_URL,
        zb_lists_ttl: float = ZB_LISTS_TTL,
    ) -> None:
        self.session = session
        self.base_url = base_url
        self.close_session = False
        self.zb_lists_ttl = zb_lists_ttl
        # (device id, hw) -> (monotonic time, {radio idx: firmware entries})
        self._zb_lists: dict[
            tuple[str, int | None], tuple[float, dict[int, list[dict[str, Any]]]]
        ] = {}

    async def __aenter__(self) -> Self:
        if self.session is None:
            self.session = ClientSession()
            self.close_session = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: object | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        if self.session is not None and self.close_session:
            await self.session.close()
            self.session = None
            self.close_session = False

    @classmethod
    def determine_firmware_type(
        cls, mode: FwMode, device: str | None = None, u_device: bool | None = None
    ) -> str:
        if mode == "zigbee":
            return "ZB"
        if u_device is None and device:
            u_device = device.endswith(("U", "u")) or "ultima" in device.lower()
        return "ESPs3" if u_device else "ESP"

    @staticmethod
    def format_release_notes(firmware: Firmware) -> str | None:
        """Format release notes for firmware."""
        if firmware.notes:
            items = (
                firmware.notes.splitlines()
                if firmware.mode in ("ESP", "ESPs3")
                else [firmware.notes]
            )
            notes = ""
            for i, v in enumerate(items):
                if i and v and not v.startswith("-"):
                    notes += f"* {v}\n"
                else:
                    notes += f"{v}\n\n"

            if firmware.dev and firmware.mode == "ZB":
                notes = "Dev firmware.\n\n" + notes
            return notes
        return None

    def parse_firmware(
        self,
        firmware_data: list[dict[str, Any]],
        fw_type: str,
        channel: FwChannel | None,
        zb_type: int | None,
    ) -> list[Firmware]:
        """Parse and format firmware items returned by the updates server."""
        client_filter = channel if fw_type != "ZB" else None
        if zb_type == 8:
            zb_type = 2
        fw: list[Firmware] = []
        for d in firmware_data:
            item = Firmware.from_dict(d)
            item.set_mode(fw_type)
            if client_filter == "release" and item.dev:
                continue
            if zb_type is not None and item.type != zb_type:
                continue
            if item.notes:
                item.notes = self.format_release_notes(item)
            fw.append(item)
        return fw

    async def get_firmware_version(
        self,
        channel: FwChannel | None,
        *,
        device: str | None = None,
        mode: FwMode = "esp32",
        zb_type: int | None = None,
        idx: int = 0,
        hw: int | None = None,
        u_device: bool | None = None,
    ) -> list[Firmware]:
        """Get firmware versions for a device and mode."""
        self._check_channel(channel)
        fw_type = self.determine_firmware_type(mode, device, u_device)
        if mode == "zigbee":
            # every radio of the device in one request v3 (kept zb_lists_ttl seconds), this one's list of it
            lists = await self._zigbee_lists(self._device_id(device), hw)
            firmware_data = lists.get(idx, [])
            if channel == "release":
                firmware_data = [d for d in firmware_data if d.get("prod")]
            return self.parse_firmware(firmware_data, fw_type, channel, zb_type)

        data = await self._fetch({"type": fw_type})
        if not isinstance(data, dict) or not isinstance(data.get("fw"), list):
            raise SmlightConnectionError("Unexpected firmware manifest response")
        return self.parse_firmware(data["fw"], fw_type, channel, zb_type)

    async def get_zigbee_updates(
        self,
        channel: FwChannel | None,
        *,
        device: str | None,
        radios: Iterable[ZbRadioVersion],
        hw: int | None = None,
        allow_zerostack: bool = True,
    ) -> dict[int, Firmware | None]:
        """The firmware update of every radio given, in one request: radio idx -> the newest firmware newer than what
        it runs (by semver when both have one, else by date), None when it is up to date.

        channel: "release" release firmware only, "dev" dev and release, "any" / None any. allow_zerostack: a radio
        that does not run ZeroStack may get a newer ZeroStack image of its type (the planned move to ZeroStack).
        """
        self._check_channel(channel)
        radios = list(radios)
        params = {"type": "ZB", "v": "3", "device": self._device_id(device)}
        if hw is not None:
            params["hw"] = str(hw)
        if channel == "release":
            params["ch"] = "0"
        elif channel == "dev":
            params["ch"] = "1"
        for r in radios:
            params[f"radio{r.idx}"] = r.slot(allow_zerostack)

        out: dict[int, Firmware | None] = {r.idx: None for r in radios}
        for idx, fw in self._v3_radios(await self._fetch(params)).items():
            if idx not in out:
                raise SmlightConnectionError(
                    f"Firmware catalog answered radio {idx}, which was not asked for"
                )
            if fw:
                out[idx] = self.parse_firmware(fw[:1], "ZB", channel, None)[0]
        return out

    @staticmethod
    def _check_channel(channel: FwChannel | None) -> None:
        if channel is not None and channel not in SEL_FW_CHANNEL.values():
            raise SmlightCatalogError(f"Unsupported firmware channel: {channel}")

    @staticmethod
    def _device_id(device: str | None) -> str:
        if device is None:
            raise SmlightCatalogError("Zigbee firmware query requires a device model")
        device_id = next(
            (
                value
                for model, value in Devices.items()
                if model.casefold() == device.casefold()
            ),
            None,
        )
        if device_id is None:
            raise SmlightCatalogError(f"Unknown device model: {device}")
        return str(device_id)

    @staticmethod
    def _v3_radios(data: Any) -> dict[int, list[dict[str, Any]]]:
        """radio idx -> firmware entries of an answer v3: {"v": 3, "device", "hw", "radios": [{"idx", "radio",
        "chip", "fw": [...]}]}. Any other shape (an older server, a broken answer) raises."""
        if (
            not isinstance(data, dict)
            or data.get("v") != 3
            or not isinstance(data.get("radios"), list)
        ):
            raise SmlightConnectionError("Unexpected firmware manifest response")
        out: dict[int, list[dict[str, Any]]] = {}
        for r in data["radios"]:
            if (
                not isinstance(r, dict)
                or not isinstance(r.get("idx"), int)
                or not isinstance(r.get("fw"), list)
                or not all(isinstance(d, dict) for d in r["fw"])
                or r["idx"] in out
            ):
                raise SmlightConnectionError("Unexpected firmware manifest response")
            out[r["idx"]] = r["fw"]
        return out

    async def _zigbee_lists(
        self, device_id: str, hw: int | None
    ) -> dict[int, list[dict[str, Any]]]:
        """Every radio's firmware list of the device (request v3 without slots), newest first."""
        key = (device_id, hw)
        cached = self._zb_lists.get(key)
        if cached is not None and time.monotonic() - cached[0] < self.zb_lists_ttl:
            return cached[1]
        params = {"type": "ZB", "v": "3", "device": device_id}
        if hw is not None:
            params["hw"] = str(hw)
        lists = self._v3_radios(await self._fetch(params))
        self._zb_lists[key] = (time.monotonic(), lists)
        return lists

    async def _fetch(self, params: dict[str, str]) -> Any:
        assert self.session is not None, "Session not created"
        try:
            async with self.session.get(self.base_url, params=params) as resp:
                if resp.status != 200:
                    raise SmlightConnectionError(f"HTTP error {resp.status}")
                text = await resp.text(encoding="utf-8")
        except (ClientConnectionError, TimeoutError) as err:
            raise SmlightConnectionError("Connection failed") from err

        try:
            return json.loads(text)
        except json.JSONDecodeError as err:
            raise SmlightConnectionError(
                "Invalid JSON received from firmware catalog"
            ) from err
