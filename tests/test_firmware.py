"""Tests for retrieving firmware information for SLZB-06x devices."""

from aiohttp import ClientSession
from aresponses import ResponsesMockServer
import pytest

from pysmlight import Api2, Firmware, FirmwareCatalog
from pysmlight.const import Actions

from . import load_fixture

host = "slzb-06.local"

MOCK_FIRMWARE_ESP = Firmware(
    ver="v2.5.2",
    mode="ESP",
    link="https://localhost/firmware.bin",
    notes="CHANGELOG v2.5.2\r\nFixed bug with the lights\nMore fixes",
)

MOCK_FIRMWARE_ZB = Firmware(
    rev="20240315",
    mode="ZB",
    link="https://localhost/firmware.bin",
    baud=115200,
    type=0,
    prod=True,
    notes=None,
)


@pytest.mark.asyncio
async def test_esp_firmware_update(aresponses: ResponsesMockServer) -> None:
    async def response_handler(request):
        params = await request.post()
        assert params["action"] == str(Actions.API_FLASH_ESP.value)
        assert params["fwUrl"] == MOCK_FIRMWARE_ESP.link
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="ok",
        )

    aresponses.add(
        host,
        "/api2",
        "POST",
        response=response_handler,
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        response = await client.fw_update(MOCK_FIRMWARE_ESP)
        assert response


@pytest.mark.asyncio
async def test_zb_firmware_update(aresponses: ResponsesMockServer) -> None:
    async def response_handler(request):
        params = await request.post()
        assert params["action"] == str(Actions.API_FLASH_ZB.value)
        assert params["fwUrl"] == MOCK_FIRMWARE_ZB.link
        assert params["fwVer"] == "20240315"
        assert params["baud"] == "115200"
        assert params["fwType"] == "0"
        assert params["fwCh"] == "0"
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="ok",
        )

    aresponses.add(
        host,
        "/api2",
        "POST",
        response=response_handler,
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        response = await client.fw_update(MOCK_FIRMWARE_ZB)
        assert response


@pytest.mark.asyncio
async def test_zb_firmware_update_idx(aresponses: ResponsesMockServer) -> None:
    async def response_handler(request):
        params = await request.post()
        assert params["action"] == str(Actions.API_FLASH_ZB.value)
        assert params["fwUrl"] == MOCK_FIRMWARE_ZB.link
        assert params["fwVer"] == "20240315"
        assert params["baud"] == "115200"
        assert params["fwType"] == "0"
        assert params["fwCh"] == "0"
        assert params["zbChipIdx"] == "1"
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="ok",
        )

    aresponses.add(
        host,
        "/api2",
        "POST",
        response=response_handler,
    )
    # info = await client.get_info()
    async with ClientSession() as session:
        client = Api2(host, session=session)
        response = await client.fw_update(MOCK_FIRMWARE_ZB, idx=1)
        assert response


@pytest.mark.asyncio
async def test_zb_old_firmware_update_idx(aresponses: ResponsesMockServer) -> None:
    async def response_handler(request):
        params = await request.post()
        assert params["action"] == str(Actions.API_FLASH_ZB.value)
        assert params["fwUrl"] == MOCK_FIRMWARE_ZB.link
        assert params["fwVer"] == "20240315"
        assert params["baud"] == "115200"
        assert params["fwType"] == "0"
        assert params["fwCh"] == "0"
        assert params["zbChipNum"] == "5"
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text="ok",
        )

    aresponses.add(
        host,
        "/api2",
        "POST",
        response=response_handler,
    )
    aresponses.add(
        host,
        "/ha_info",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-info.json"),
        ),
    )

    async with ClientSession() as session:
        client = Api2(host, session=session)
        info = await client.get_info()
        assert info.sw_version == "v2.5.2"
        response = await client.fw_update(MOCK_FIRMWARE_ZB, idx=1)
        assert response


async def test_format_release_notes() -> None:
    """Test formatting release notes."""
    firmware = MOCK_FIRMWARE_ESP
    formatted = FirmwareCatalog.format_release_notes(firmware)
    assert formatted
    assert (
        formatted == "CHANGELOG v2.5.2\n\n* Fixed bug with the lights\n* More fixes\n"
    )

    firmware = MOCK_FIRMWARE_ZB
    formatted = FirmwareCatalog.format_release_notes(firmware)
    assert formatted is None


async def test_info_get_firmware_zb(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
        ),
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        fw = await client.get_firmware_version("dev", device="SLZB-06M", mode="zigbee")
        assert fw
        assert len(fw) == 5
        firmware = fw[0]
        assert firmware.link
        assert firmware.mode == "ZB"
        assert firmware.dev is True
        assert firmware.ver == "20240510"
        assert firmware.type == 0


async def test_info_get_firmware_zb_filtered(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
        ),
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        fw = await client.get_firmware_version(
            "dev", device="SLZB-06M", mode="zigbee", zb_type=0
        )
        assert fw
        assert len(fw) == 3
        firmware = fw[0]
        assert firmware.link
        assert firmware.mode == "ZB"
        assert firmware.dev is True
        assert firmware.ver == "20240510"
        assert firmware.type == 0


async def test_info_get_firmware_zb2(aresponses: ResponsesMockServer) -> None:
    """Test getting ZB firmware information for second radio."""
    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb2-fw.json"),
        ),
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        fw = await client.get_firmware_version(
            "dev", device="SLZB-MR1", mode="zigbee", idx=1
        )
        assert fw
        assert len(fw) == 9
        firmware = fw[0]
        assert firmware.link
        assert firmware.mode == "ZB"
        assert firmware.dev is True
        assert firmware.ver == "20240716"
        assert firmware.type == 0


async def test_info_get_firmware_esp(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        host,
        "/ha_info",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-info.json"),
        ),
    )
    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-esp-fw.json"),
        ),
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        info = await client.get_info()
        fw = await client.get_firmware_version("release", device=info.model)
        assert fw
        firmware = fw[0]
        assert len(firmware.link) > 20
        assert firmware.mode == "ESP"
        assert firmware.dev is False
        assert firmware.rev == "20240229"
        assert firmware.ver == "v2.0.18"
        assert firmware.type is None
        assert firmware.notes
        assert len(firmware.notes.split("\n")) == 5


async def test_info_get_firmware_espu(aresponses: ResponsesMockServer) -> None:
    aresponses.add(
        host,
        "/ha_info",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-ultima-info.json"),
        ),
    )
    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06U-esp-fw.json"),
        ),
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        info = await client.get_info()
        fw = await client.get_firmware_version("release", device=info.model)
        assert fw
        firmware = fw[0]
        assert len(firmware.link) > 20
        assert firmware.mode == "ESPs3"
        assert firmware.dev is False
        assert firmware.rev == "20250829"
        assert firmware.ver == "v3.0.0"
        assert firmware.type is None
        assert firmware.notes
        assert len(firmware.notes.split("\n")) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("channel", "ch"), [("release", "0"), ("dev", None)])
async def test_api2_zigbee_channel_passthrough(
    aresponses: ResponsesMockServer, channel: str, ch: str | None
) -> None:
    async def handler(request):
        expected = {
            "type": "ZB",
            "format": "slzb",
            "device": "0",
            "idx": "0",
        }
        if ch is not None:
            expected["ch"] = ch
        assert request.method == "GET"
        assert dict(request.query) == expected
        assert "curFw" not in request.query
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
        )

    aresponses.add(
        "updates.smlight.tech", "/services/api/slzb-06x-ota.php", "GET", handler
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        firmware = await client.get_firmware_version(
            channel, device="SLZB-06", mode="zigbee"
        )
    assert firmware is not None
    assert len(firmware) == 5


@pytest.mark.asyncio
async def test_api2_zigbee_type_filter(aresponses: ResponsesMockServer) -> None:
    async def handler(request):
        assert dict(request.query) == {
            "type": "ZB",
            "format": "slzb",
            "device": "0",
            "idx": "0",
        }
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
        )

    aresponses.add(
        "updates.smlight.tech", "/services/api/slzb-06x-ota.php", "GET", handler
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        firmware = await client.get_firmware_version(
            "dev", device="SLZB-06", mode="zigbee", zb_type=0
        )
    assert firmware is not None
    assert len(firmware) == 3
    assert {item.type for item in firmware} == {0}


@pytest.mark.asyncio
async def test_info_get_firmware_none(aresponses: ResponsesMockServer) -> None:
    async def handler(request):
        assert dict(request.query) == {
            "type": "ZB",
            "format": "slzb",
            "device": "0",
            "idx": "0",
            "ch": "0",
        }
        return aresponses.Response(status=200, text="[]")

    aresponses.add(
        "updates.smlight.tech", "/services/api/slzb-06x-ota.php", "GET", handler
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        firmware = await client.get_firmware_version(
            "release", device="SLZB-06", mode="zigbee"
        )
    assert firmware == []


@pytest.mark.asyncio
async def test_api2_zigbee_hw_passthrough(aresponses: ResponsesMockServer) -> None:
    async def handler(request):
        assert request.method == "GET"
        assert dict(request.query) == {
            "type": "ZB",
            "format": "slzb",
            "device": "27",
            "idx": "1",
            "hw": "171",
            "ch": "0",
        }
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
        )

    aresponses.add(
        "updates.smlight.tech", "/services/api/slzb-06x-ota.php", "GET", handler
    )
    async with ClientSession() as session:
        client = Api2(host, session=session)
        firmware = await client.get_firmware_version(
            "release", device="SLZB-Ultima3", mode="zigbee", idx=1, hw=171
        )
    assert firmware is not None
    assert len(firmware) == 5


@pytest.mark.asyncio
async def test_mr3u_device_id() -> None:
    """Test that SLZB-MR3U subdevice lookup returns device ID 23."""
    from pysmlight.const import Devices

    assert Devices.get("SLZB-MR3U") == 23


@pytest.mark.asyncio
async def test_api2_firmware_etag_conditional_requests(
    aresponses: ResponsesMockServer,
) -> None:
    """Test Api2.get_firmware_version sends If-None-Match and isolates ESP/ESPs3/ZB."""
    routes: dict[tuple[tuple[str, str], ...], tuple[str, str]] = {
        (("type", "ESP"),): ('W/"esp-etag"', load_fixture("slzb-06-esp-fw.json")),
        (("type", "ESPs3"),): ('W/"esps3-etag"', load_fixture("slzb-06U-esp-fw.json")),
        (
            ("device", "1"),
            ("format", "slzb"),
            ("idx", "0"),
            ("type", "ZB"),
        ): ('W/"zb-etag"', load_fixture("slzb-06-zb-fw.json")),
    }
    seen_requests: list[tuple[str, str | None, int]] = []

    async def ota_handler(request):
        query_key = tuple(sorted(request.query.items()))
        etag, body = routes[query_key]
        inm = request.headers.get("If-None-Match")
        if inm == etag:
            seen_requests.append((request.query["type"], inm, 304))
            return aresponses.Response(status=304)
        seen_requests.append((request.query["type"], inm, 200))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json", "Etag": etag},
            text=body,
        )

    aresponses.add(
        "updates.smlight.tech",
        "/services/api/slzb-06x-ota.php",
        "GET",
        ota_handler,
        repeat=aresponses.INFINITY,
    )
    aresponses.add(
        host,
        "/ha_info",
        "GET",
        aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-ultima-info.json"),
        ),
    )

    async with ClientSession() as session:
        client = Api2(host, session=session)
        esp_first = await client.get_firmware_version("release", device="SLZB-06")
        esp_second = await client.get_firmware_version("release", device="SLZB-06")
        zb_first = await client.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee"
        )
        zb_second = await client.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee"
        )
        info = await client.get_info()
        assert info.u_device is True
        esps3_first = await client.get_firmware_version("release", device=info.model)
        esps3_second = await client.get_firmware_version("release", device=info.model)

    assert seen_requests == [
        ("ESP", None, 200),
        ("ESP", 'W/"esp-etag"', 304),
        ("ZB", None, 200),
        ("ZB", 'W/"zb-etag"', 304),
        ("ESPs3", None, 200),
        ("ESPs3", 'W/"esps3-etag"', 304),
    ]
    assert esp_second == esp_first
    assert len(esp_second) == 3
    assert all(item.mode == "ESP" for item in esp_second)
    assert zb_second == zb_first
    assert len(zb_second) == 5
    assert esps3_second == esps3_first
    assert len(esps3_second) == 3
    assert all(item.mode == "ESPs3" for item in esps3_second)
    assert [item.ver for item in esps3_second] != [item.ver for item in esp_second]
