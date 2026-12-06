from __future__ import annotations

from dataclasses import dataclass, replace
import json
import re
from typing import Any, Literal, Self

from aiohttp import ClientSession
from aiohttp.client_exceptions import ClientError
from multidict import CIMultiDictProxy

from .const import FW_URL, SEL_FW_CHANNEL, Devices, FwChannel
from .exceptions import SmlightCatalogError, SmlightConnectionError
from .models import Firmware

FwMode = Literal["esp32", "zigbee"]
ManifestCacheKey = tuple[str, tuple[tuple[str, str], ...]]

_MAX_CACHE_ENTRIES = 128
_MAX_ETAG_LENGTH = 512
_ETAG_RE = re.compile(r'(?:W/)?"[\x21\x23-\x7e]*"')


@dataclass(frozen=True, slots=True)
class _CachedManifest:
    etag: str
    firmware: tuple[Firmware, ...]


class FirmwareCatalog:
    """Firmware catalog for SMLIGHT devices."""

    def __init__(
        self,
        session: ClientSession | None = None,
        base_url: str = FW_URL,
        *,
        max_cache_entries: int = _MAX_CACHE_ENTRIES,
    ) -> None:
        if max_cache_entries < 0:
            raise ValueError("max_cache_entries must be non-negative")
        self.session = session
        self.base_url = base_url
        self.close_session = False
        self._max_cache_entries = max_cache_entries
        self._cache: dict[ManifestCacheKey, _CachedManifest] = {}
        self._cache_generation = 0

    def clear_cache(self) -> None:
        """Clear cached firmware manifests and ETags."""
        self._cache.clear()
        self._cache_generation += 1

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
        parsed = self._parse_manifest_items(firmware_data, fw_type)
        return self._filter_firmware(parsed, fw_type, channel, zb_type)

    def _parse_manifest_items(
        self,
        firmware_data: list[dict[str, Any]],
        fw_type: str,
    ) -> tuple[Firmware, ...]:
        items: list[Firmware] = []
        for d in firmware_data:
            if not isinstance(d, dict):
                raise SmlightCatalogError("Unexpected firmware manifest response")
            try:
                item = Firmware.from_dict(d)
            except (ValueError, TypeError) as err:
                raise SmlightCatalogError(
                    "Unexpected firmware manifest response"
                ) from err
            item.set_mode(fw_type)
            if item.notes:
                item.notes = self.format_release_notes(item)
            items.append(item)
        return tuple(items)

    @staticmethod
    def _filter_firmware(
        firmware_items: tuple[Firmware, ...],
        fw_type: str,
        channel: FwChannel | None,
        zb_type: int | None,
    ) -> list[Firmware]:
        client_filter = channel if fw_type != "ZB" else None
        if zb_type == 8:
            zb_type = 2
        fw: list[Firmware] = []
        for item in firmware_items:
            if client_filter == "release" and item.dev:
                continue
            if zb_type is not None and item.type != zb_type:
                continue
            fw.append(replace(item))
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
            params = self._zigbee_params(channel, device, idx, hw)
        else:
            params = {"type": fw_type}

        firmware_items = await self._fetch(params, mode, fw_type)

        return self._filter_firmware(firmware_items, fw_type, channel, zb_type)

    @staticmethod
    def _check_channel(channel: FwChannel | None) -> None:
        if channel is not None and channel not in SEL_FW_CHANNEL.values():
            raise SmlightCatalogError(f"Unsupported firmware channel: {channel}")

    @staticmethod
    def _zigbee_params(
        channel: FwChannel | None, device: str | None, idx: int, hw: int | None
    ) -> dict[str, str]:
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
        params = {
            "type": "ZB",
            "format": "slzb",
            "device": str(device_id),
            "idx": str(idx),
        }
        if hw is not None:
            params["hw"] = str(hw)
        if channel == "release":
            # Catalog channels use 0 for production, unlike SEL_FW_CHANNEL.
            params["ch"] = "0"
        return params

    def _cache_key(self, params: dict[str, str]) -> ManifestCacheKey:
        return (self.base_url, tuple(sorted(params.items())))

    @staticmethod
    def _normalize_etag(etag: str) -> str | None:
        normalized = etag.strip()
        if not normalized or len(normalized) > _MAX_ETAG_LENGTH:
            return None
        if _ETAG_RE.fullmatch(normalized) is None:
            return None
        return normalized

    @classmethod
    def _extract_etag(cls, headers: CIMultiDictProxy[str]) -> str | None:
        raw_values = headers.getall("ETag", ())
        if not raw_values:
            return None
        normalized: set[str] = set()
        for value in raw_values:
            etag = cls._normalize_etag(value)
            if etag is None:
                return None
            normalized.add(etag)
        if len(normalized) != 1:
            return None
        return next(iter(normalized))

    @staticmethod
    def _extract_firmware_data(data: Any, mode: FwMode) -> list[dict[str, Any]]:
        if mode == "zigbee":
            if not isinstance(data, list):
                raise SmlightCatalogError("Unexpected firmware manifest response")
            return data
        if not isinstance(data, dict) or not isinstance(data.get("fw"), list):
            raise SmlightCatalogError("Unexpected firmware manifest response")
        return data["fw"]

    def _store_cache_entry(
        self, cache_key: ManifestCacheKey, entry: _CachedManifest
    ) -> None:
        if self._max_cache_entries <= 0:
            return
        self._cache.pop(cache_key, None)
        self._cache[cache_key] = entry
        while len(self._cache) > self._max_cache_entries:
            self._cache.pop(next(iter(self._cache)))

    def _is_cache_current(
        self,
        cache_key: ManifestCacheKey,
        cache_generation: int,
        cached: _CachedManifest | None,
    ) -> bool:
        return (
            self._cache_generation == cache_generation
            and self._cache.get(cache_key) is cached
        )

    def _refresh_cached_manifest(
        self,
        cache_key: ManifestCacheKey,
        cache_generation: int,
        cached: _CachedManifest,
        resp_etag: str | None,
    ) -> tuple[Firmware, ...]:
        if not self._is_cache_current(cache_key, cache_generation, cached):
            return cached.firmware
        entry = (
            _CachedManifest(etag=resp_etag, firmware=cached.firmware)
            if resp_etag and resp_etag != cached.etag
            else cached
        )
        self._store_cache_entry(cache_key, entry)
        return cached.firmware

    async def _fetch(
        self, params: dict[str, str], mode: FwMode, fw_type: str
    ) -> tuple[Firmware, ...]:
        assert self.session is not None, "Session not created"
        cache_key = self._cache_key(params)
        cache_generation = self._cache_generation
        cached = self._cache.get(cache_key)
        headers = {"If-None-Match": cached.etag} if cached is not None else None

        try:
            async with self.session.get(
                self.base_url, params=params, headers=headers
            ) as resp:
                if resp.status == 304 and cached is not None:
                    return self._refresh_cached_manifest(
                        cache_key,
                        cache_generation,
                        cached,
                        self._extract_etag(resp.headers),
                    )
                if resp.status != 200:
                    raise SmlightConnectionError(f"HTTP error {resp.status}")
                resp_etag = self._extract_etag(resp.headers)
                text = await resp.text(encoding="utf-8")
        except (ClientError, TimeoutError) as err:
            raise SmlightConnectionError("Connection failed") from err
        except UnicodeDecodeError as err:
            raise SmlightCatalogError(
                "Invalid UTF-8 received from firmware catalog"
            ) from err

        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            raise SmlightCatalogError(
                "Invalid JSON received from firmware catalog"
            ) from err

        raw_items = self._extract_firmware_data(data, mode)
        firmware = self._parse_manifest_items(raw_items, fw_type)
        if not self._is_cache_current(cache_key, cache_generation, cached):
            return firmware
        if resp_etag is not None:
            self._store_cache_entry(
                cache_key,
                _CachedManifest(
                    etag=resp_etag,
                    firmware=firmware,
                ),
            )
        else:
            self._cache.pop(cache_key, None)

        return firmware
