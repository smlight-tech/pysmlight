"""Tests for firmware catalog requests and response parsing."""

from unittest.mock import patch

from aiohttp import ClientSession
from aiohttp.client_exceptions import ClientConnectionError
from aresponses import ResponsesMockServer
import pytest

from pysmlight.catalog import FirmwareCatalog, FwChannel, ZbRadioVersion
from pysmlight.exceptions import (
    SmlightCatalogError,
    SmlightConnectionError,
    SmlightError,
)
from pysmlight.models import Firmware, Radio

from . import load_fixture, zb_v3

FW_HOST = "updates.smlight.tech"
FW_PATH = "/services/api/slzb-06x-ota.php"


def test_determine_firmware_type() -> None:
    assert FirmwareCatalog.determine_firmware_type("zigbee") == "ZB"
    assert FirmwareCatalog.determine_firmware_type("esp32") == "ESP"
    assert FirmwareCatalog.determine_firmware_type("esp32", "SLZB-06") == "ESP"
    assert FirmwareCatalog.determine_firmware_type("esp32", "SLZB-06U") == "ESPs3"
    assert FirmwareCatalog.determine_firmware_type("esp32", "SLZB-Ultima4") == "ESPs3"
    assert FirmwareCatalog.determine_firmware_type("esp32", u_device=True) == "ESPs3"


def test_format_release_notes() -> None:
    firmware = Firmware(
        ver="v2.5.2",
        mode="ESP",
        notes="CHANGELOG v2.5.2\r\nFixed bug with the lights\nMore fixes",
    )
    assert FirmwareCatalog.format_release_notes(firmware) == (
        "CHANGELOG v2.5.2\n\n* Fixed bug with the lights\n* More fixes\n"
    )
    firmware_esps3 = Firmware(
        ver="v3.0.0",
        mode="ESPs3",
        notes="CHANGELOG v3.0.0\r\nUSB Passthrough added\nBug fixes",
    )
    assert FirmwareCatalog.format_release_notes(firmware_esps3) == (
        "CHANGELOG v3.0.0\n\n* USB Passthrough added\n* Bug fixes\n"
    )
    assert FirmwareCatalog.format_release_notes(Firmware(mode="ZB")) is None
    assert (
        FirmwareCatalog.format_release_notes(
            Firmware(rev="20240510", mode="ZB", dev=True, notes="New features")
        )
        == "Dev firmware.\n\nNew features\n\n"
    )


@pytest.mark.parametrize(
    ("channel", "expected_count"),
    [("release", 1), ("dev", 2), ("any", 2), (None, 2)],
)
def test_parse_esp_channels(channel: FwChannel | None, expected_count: int) -> None:
    firmware = FirmwareCatalog().parse_firmware(
        [{"ver": "v2.0.0", "dev": False}, {"ver": "v2.1.0.dev1", "dev": True}],
        "ESP",
        channel,
        None,
    )
    assert len(firmware) == expected_count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("u_device", "fixture", "channel", "expected_count", "fw_type"),
    [
        (False, "slzb-06-esp-fw.json", "release", 3, "ESP"),
        (False, "slzb-06-esp-fw.json", "dev", 3, "ESP"),
        (False, "slzb-06-esp-fw.json", "any", 3, "ESP"),
        (False, "slzb-06-esp-fw.json", None, 3, "ESP"),
        (True, "slzb-06U-esp-fw.json", "release", 3, "ESPs3"),
        (True, "slzb-06U-esp-fw.json", "dev", 3, "ESPs3"),
        (True, "slzb-06U-esp-fw.json", "any", 3, "ESPs3"),
    ],
)
async def test_esp_request_and_channel_filter(
    aresponses: ResponsesMockServer,
    u_device: bool,
    fixture: str,
    channel: FwChannel | None,
    expected_count: int,
    fw_type: str,
) -> None:
    async def handler(request):
        assert request.method == "GET"
        assert dict(request.query) == {"type": fw_type}
        assert not {"device", "idx", "hw", "ch", "curFw"} & request.query.keys()
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture(fixture),
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", handler)
    async with FirmwareCatalog() as catalog:
        firmware = await catalog.get_firmware_version(
            channel,
            device="SLZB-06",
            mode="esp32",
            idx=3,
            hw=171,
            u_device=u_device,
        )
    assert firmware is not None
    assert len(firmware) == expected_count
    assert all(item.mode == fw_type for item in firmware)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "expected_count"),
    [("release", 3), ("dev", 5), ("any", 5), (None, 5)],
)
async def test_zigbee_query_channel(
    aresponses: ResponsesMockServer, channel: FwChannel | None, expected_count: int
) -> None:
    """Every radio's list in one request v3; the channel is filtered here (release: release entries only)."""

    async def handler(request):
        assert request.method == "GET"
        assert dict(request.query) == {
            "type": "ZB",
            "v": "3",
            "device": "27",
            "hw": "171",
        }
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=zb_v3({0: "slzb-06-zb2-fw.json", 1: "slzb-06-zb-fw.json"}),
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", handler)
    async with FirmwareCatalog() as catalog:
        firmware = await catalog.get_firmware_version(
            channel, device="SLZB-Ultima3", mode="zigbee", idx=1, hw=171
        )
    assert firmware is not None and len(firmware) == expected_count
    if channel == "release":
        assert all(item.prod for item in firmware)


@pytest.mark.asyncio
async def test_zigbee_lists_one_request_for_every_radio(
    aresponses: ResponsesMockServer,
) -> None:
    """The per radio calls of one update cycle ask the server once (the lists are kept zb_lists_ttl seconds)."""
    aresponses.add(
        FW_HOST,
        FW_PATH,
        "GET",
        aresponses.Response(
            status=200,
            text=zb_v3({0: "slzb-06-zb-fw.json", 1: "slzb-06-zb2-fw.json"}),
        ),
    )
    async with FirmwareCatalog() as catalog:
        first = await catalog.get_firmware_version(
            "any", device="SLZB-MR1", mode="zigbee", idx=0
        )
        second = await catalog.get_firmware_version(
            "any", device="SLZB-MR1", mode="zigbee", idx=1
        )
        third = await catalog.get_firmware_version(
            "any", device="SLZB-MR1", mode="zigbee", idx=2
        )
    assert (len(first), len(second), third) == (5, 9, [])
    aresponses.assert_plan_strictly_followed()


@pytest.mark.asyncio
async def test_zigbee_lists_asked_again_after_ttl(
    aresponses: ResponsesMockServer,
) -> None:
    for _ in range(2):
        aresponses.add(
            FW_HOST,
            FW_PATH,
            "GET",
            aresponses.Response(status=200, text=zb_v3({0: "slzb-06-zb-fw.json"})),
        )
    async with FirmwareCatalog(zb_lists_ttl=0) as catalog:
        for _ in range(2):
            await catalog.get_firmware_version("any", device="SLZB-06M", mode="zigbee")
    aresponses.assert_plan_strictly_followed()


def test_zb_radio_version_slot() -> None:
    """radio<idx> of a request v3: <families>:<type>:<version>[:<rev>]."""
    # a radio of any firmware: its own or a newer ZeroStack image (the planned move), by its date
    assert ZbRadioVersion(0, 0, "20240716").slot() == "0,1:0:20240716"
    assert ZbRadioVersion(0, 0, 20240716).slot(allow_zerostack=False) == "0:0:20240716"
    # a ZeroStack radio: by its semver (no "v", no build part) and its date
    assert (
        ZbRadioVersion(1, 0, "20261129", "v1.0.0+g337ce448", zerostack=True).slot()
        == "1:0:1.0.0:20261129"
    )
    assert ZbRadioVersion(1, 0, None, "1.0.0", zerostack=True).slot() == "1:0:1.0.0"
    # unknown or custom firmware: no version, the newest; a border router runs Thread RCP firmware
    assert ZbRadioVersion(0, 0, "-1").slot() == "0,1:0:"
    assert ZbRadioVersion(0, 8, None).slot() == "0,1:2:"
    # a semver the server does not take: by date
    assert (
        ZbRadioVersion(1, 0, "20261129", "1.0 beta", zerostack=True).slot()
        == "1:0:20261129"
    )
    # the radio of an Info: its index and mode must be known, never guessed
    radio = Radio(chip_index=1, zb_type=1, zb_version="20240716")
    assert ZbRadioVersion.from_radio(radio) == ZbRadioVersion(1, 1, "20240716")
    for bad in (Radio(chip_index=None, zb_type=0), Radio(chip_index=0, zb_type=None)):
        with pytest.raises(SmlightCatalogError, match="chip_index / zb_type"):
            ZbRadioVersion.from_radio(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "ch"),
    [("release", "0"), ("dev", "1"), ("any", None), (None, None)],
)
async def test_zigbee_updates_one_request(
    aresponses: ResponsesMockServer, channel: FwChannel | None, ch: str | None
) -> None:
    """Every radio's update in one request v3 with a slot per radio."""
    zs = {
        "type": 0,
        "baud": 115200,
        "prod": True,
        "rev": "20261204",
        "semver": "1.0.1",
        "notes": "ZEROSTACK v1.0.1",
        "link": "https://updates.example/zerostack-20261204.bin",
        "zs": True,
        "family": 1,
    }

    async def handler(request):
        expected = {
            "type": "ZB",
            "v": "3",
            "device": "27",
            "hw": "104",
            "radio0": "0,1:0:20250212",
            "radio1": "1:0:1.0.0:20261129",
        }
        if ch is not None:
            expected["ch"] = ch
        assert dict(request.query) == expected
        return aresponses.Response(
            status=200,
            text=zb_v3({0: [], 1: [zs]}, device="27"),
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", handler)
    async with FirmwareCatalog() as catalog:
        updates = await catalog.get_zigbee_updates(
            channel,
            device="SLZB-Ultima3",
            hw=104,
            radios=[
                ZbRadioVersion(0, 0, "20250212"),
                ZbRadioVersion(1, 0, "20261129", "1.0.0", zerostack=True),
            ],
        )
    assert updates[0] is None
    fw = updates[1]
    assert fw is not None
    assert (fw.mode, fw.ver, fw.semver, fw.zs, fw.family, fw.dev) == (
        "ZB",
        "20261204",
        "1.0.1",
        True,
        1,
        False,
    )
    assert fw.version_label == "1.0.1 (20261204)"
    assert fw.link == zs["link"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "radios",
    [
        '[{"idx": 0, "radio": "r0", "chip": null}]',  # no fw
        '[{"idx": "0", "radio": "r0", "chip": null, "fw": []}]',  # idx not a number
        '[{"idx": 0, "radio": "r0", "chip": null, "fw": ["x"]}]',  # an entry not an object
        '[{"idx": 0, "fw": []}, {"idx": 0, "fw": []}]',  # a radio twice
        '["r0"]',
    ],
)
async def test_zigbee_broken_answer_raises(
    aresponses: ResponsesMockServer, radios: str
) -> None:
    body = f'{{"v": 3, "device": "0", "hw": null, "radios": {radios}}}'
    for _ in range(2):
        aresponses.add(
            FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=body)
        )
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="Unexpected firmware"):
            await catalog.get_firmware_version("any", device="SLZB-06", mode="zigbee")
        with pytest.raises(SmlightConnectionError, match="Unexpected firmware"):
            await catalog.get_zigbee_updates(
                "any", device="SLZB-06", radios=[ZbRadioVersion(0, 0, "20240716")]
            )


@pytest.mark.asyncio
async def test_zigbee_updates_radio_not_asked_raises(
    aresponses: ResponsesMockServer,
) -> None:
    aresponses.add(
        FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=zb_v3({1: []}))
    )
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="not asked for"):
            await catalog.get_zigbee_updates(
                "any", device="SLZB-06", radios=[ZbRadioVersion(0, 0, "20240716")]
            )


@pytest.mark.asyncio
async def test_zigbee_updates_slot_error_is_no_update(
    aresponses: ResponsesMockServer,
) -> None:
    body = '{"v": 3, "device": "0", "hw": null, "radios": [{"idx": 0, "radio": "r0", "chip": null, "fw": [], "error": "format"}]}'
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=body))
    async with FirmwareCatalog() as catalog:
        updates = await catalog.get_zigbee_updates(
            "release", device="SLZB-06", radios=[ZbRadioVersion(0, 0, "20240716")]
        )
    assert updates == {0: None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("zb_type", "expected_count", "expected_type"),
    [(0, 3, 0), (8, 1, 2)],
)
async def test_zigbee_type_filter_is_client_side(
    aresponses: ResponsesMockServer,
    zb_type: int,
    expected_count: int,
    expected_type: int,
) -> None:
    async def handler(request):
        assert dict(request.query) == {"type": "ZB", "v": "3", "device": "27"}
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=zb_v3({0: "slzb-06-zb-fw.json"}),
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", handler)
    async with FirmwareCatalog() as catalog:
        firmware = await catalog.get_firmware_version(
            "any", device="SLZB-Ultima3", mode="zigbee", zb_type=zb_type
        )
    assert firmware is not None
    assert len(firmware) == expected_count
    assert {item.type for item in firmware} == {expected_type}


@pytest.mark.asyncio
async def test_zigbee_empty_list_returns_empty(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=zb_v3({}))
    )
    async with FirmwareCatalog() as catalog:
        assert (
            await catalog.get_firmware_version(
                "release", device="SLZB-06M", mode="zigbee"
            )
            == []
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "device", "body"),
    [
        ("zigbee", "SLZB-06M", '{"fw": []}'),
        # the answer of an update server without requests v3
        ("zigbee", "SLZB-06M", "[]"),
        ("zigbee", "SLZB-06M", '{"v": 2, "radios": []}'),
        ("esp32", None, "[]"),
        ("esp32", None, "{}"),
    ],
)
async def test_unexpected_manifest_shape_raises(
    aresponses: ResponsesMockServer, mode: str, device: str | None, body: str
) -> None:
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=body))
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="Unexpected firmware"):
            await catalog.get_firmware_version("any", mode=mode, device=device)


@pytest.mark.asyncio
async def test_non_200_raises(aresponses: ResponsesMockServer) -> None:
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=404))
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="HTTP error 404"):
            await catalog.get_firmware_version("any")


@pytest.mark.asyncio
async def test_invalid_json_raises(aresponses: ResponsesMockServer) -> None:
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text="no"))
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="Invalid JSON"):
            await catalog.get_firmware_version("any")


@pytest.mark.asyncio
async def test_connection_error_is_wrapped() -> None:
    async with ClientSession() as session:
        catalog = FirmwareCatalog(session=session)
        with patch.object(
            session, "get", side_effect=ClientConnectionError("mocked failure")
        ):
            with pytest.raises(SmlightConnectionError, match="Connection failed"):
                await catalog.get_firmware_version("any")


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["beta", "invalid"])
async def test_invalid_channel_raises(channel: str) -> None:
    async with FirmwareCatalog() as catalog:
        with pytest.raises(
            SmlightCatalogError, match="Unsupported firmware channel"
        ) as exc_info:
            await catalog.get_firmware_version(channel)
        assert isinstance(exc_info.value, SmlightConnectionError)
        assert isinstance(exc_info.value, SmlightError)
        assert isinstance(exc_info.value, ValueError)


@pytest.mark.asyncio
async def test_zigbee_requires_device() -> None:
    async with FirmwareCatalog() as catalog:
        with pytest.raises(
            SmlightCatalogError, match="requires a device model"
        ) as exc_info:
            await catalog.get_firmware_version("any", mode="zigbee")
        assert isinstance(exc_info.value, SmlightConnectionError)
        assert isinstance(exc_info.value, SmlightError)
        assert isinstance(exc_info.value, ValueError)


@pytest.mark.asyncio
async def test_zigbee_unknown_device_raises() -> None:
    async with FirmwareCatalog() as catalog:
        with pytest.raises(
            SmlightCatalogError, match="Unknown device model"
        ) as exc_info:
            await catalog.get_firmware_version("any", device="UNKNOWN", mode="zigbee")
        assert isinstance(exc_info.value, SmlightConnectionError)
        assert isinstance(exc_info.value, SmlightError)
        assert isinstance(exc_info.value, ValueError)


@pytest.mark.asyncio
async def test_owned_and_passed_sessions(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        FW_HOST,
        FW_PATH,
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-esp-fw.json"),
        ),
    )
    async with FirmwareCatalog() as catalog:
        owned_session = catalog.session
        await catalog.get_firmware_version("any")
    assert isinstance(owned_session, ClientSession)
    assert owned_session.closed

    session = ClientSession()
    assert isinstance(session, ClientSession)
    async with FirmwareCatalog(session=session) as catalog:
        assert catalog.session is session
    assert isinstance(session, ClientSession)
    assert not session.closed
    await session.close()
