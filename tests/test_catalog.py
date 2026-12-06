"""Tests for firmware catalog requests and response parsing."""

import asyncio
import json
from unittest.mock import patch

from aiohttp import ClientSession
from aiohttp.client_exceptions import ClientConnectionError
from aresponses import ResponsesMockServer
import pytest

from pysmlight.catalog import FirmwareCatalog, FwChannel
from pysmlight.exceptions import (
    SmlightCatalogError,
    SmlightConnectionError,
    SmlightError,
)
from pysmlight.models import Firmware

from . import load_fixture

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
    ("channel", "ch"),
    [("release", "0"), ("dev", None), ("any", None), (None, None)],
)
async def test_zigbee_query_channel(
    aresponses: ResponsesMockServer, channel: FwChannel | None, ch: str | None
) -> None:
    async def handler(request):
        expected = {
            "type": "ZB",
            "format": "slzb",
            "device": "27",
            "idx": "1",
            "hw": "171",
        }
        assert request.method == "GET"
        if ch is not None:
            expected["ch"] = ch
        assert dict(request.query) == expected
        # The catalog returns a different list depending on the wire channel.
        manifest = json.loads(load_fixture("slzb-06-zb-fw.json"))
        if request.query.get("ch") == "0":
            manifest = [item for item in manifest if item.get("prod", False)]
        elif request.query.get("ch") == "1":
            manifest = [item for item in manifest if not item.get("prod", False)]
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=json.dumps(manifest),
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", handler)
    async with FirmwareCatalog() as catalog:
        firmware = await catalog.get_firmware_version(
            channel, device="SLZB-Ultima3", mode="zigbee", idx=1, hw=171
        )
    assert firmware is not None
    assert [item.prod for item in firmware] == (
        [True, True, True] if channel == "release" else [False, False, True, True, True]
    )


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
        assert dict(request.query) == {
            "type": "ZB",
            "format": "slzb",
            "device": "27",
            "idx": "0",
        }
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json"},
            text=load_fixture("slzb-06-zb-fw.json"),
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
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text="[]"))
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
        ("esp32", None, "[]"),
        ("esp32", None, "{}"),
    ],
)
async def test_unexpected_manifest_shape_raises(
    aresponses: ResponsesMockServer, mode: str, device: str | None, body: str
) -> None:
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=200, text=body))
    async with FirmwareCatalog() as catalog:
        with pytest.raises(
            SmlightCatalogError, match="Unexpected firmware"
        ) as exc_info:
            await catalog.get_firmware_version("any", mode=mode, device=device)
        assert isinstance(exc_info.value, SmlightConnectionError)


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
        with pytest.raises(SmlightCatalogError, match="Invalid JSON") as exc_info:
            await catalog.get_firmware_version("any")
        assert isinstance(exc_info.value, SmlightConnectionError)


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "device", "u_device", "fixture", "expected_count", "expected_mode"),
    [
        ("esp32", "SLZB-06", False, "slzb-06-esp-fw.json", 3, "ESP"),
        ("esp32", "SLZB-06U", True, "slzb-06U-esp-fw.json", 3, "ESPs3"),
        ("zigbee", "SLZB-06M", False, "slzb-06-zb-fw.json", 5, "ZB"),
    ],
)
async def test_etag_and_if_none_match_304_all_manifest_types(
    aresponses: ResponsesMockServer,
    mode: str,
    device: str,
    u_device: bool,
    fixture: str,
    expected_count: int,
    expected_mode: str,
) -> None:
    etag = 'W/"45262a745158c62d9a91a27c"'
    seen_if_none_match: list[str | None] = []

    async def first_handler(request):
        seen_if_none_match.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json", "Etag": etag},
            text=load_fixture(fixture),
        )

    async def second_handler(request):
        seen_if_none_match.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", first_handler)
    aresponses.add(FW_HOST, FW_PATH, "GET", second_handler)

    async with FirmwareCatalog() as catalog:
        first = await catalog.get_firmware_version(
            "any", device=device, mode=mode, u_device=u_device
        )
        second = await catalog.get_firmware_version(
            "any", device=device, mode=mode, u_device=u_device
        )

    assert seen_if_none_match == [None, etag]
    assert len(first) == expected_count
    assert second == first
    assert all(item.mode == expected_mode for item in second)


@pytest.mark.asyncio
async def test_etag_304_reapplies_esp_channel_filter(
    aresponses: ResponsesMockServer,
) -> None:
    etag = 'W/"esp-channels"'
    payload = (
        '{"fw": ['
        '{"ver": "v2.0.0", "dev": false, "notes": "stable"},'
        '{"ver": "v2.1.0.dev1", "dev": true, "notes": "dev"}'
        "]}"
    )

    async def first_handler(request):
        assert "If-None-Match" not in request.headers
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json", "ETag": etag},
            text=payload,
        )

    async def second_handler(request):
        assert request.headers.get("If-None-Match") == etag
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", first_handler)
    aresponses.add(FW_HOST, FW_PATH, "GET", second_handler)

    async with FirmwareCatalog() as catalog:
        release_fw = await catalog.get_firmware_version("release", mode="esp32")
        dev_fw = await catalog.get_firmware_version("dev", mode="esp32")

    assert [fw.ver for fw in release_fw] == ["v2.0.0"]
    assert [fw.ver for fw in dev_fw] == ["v2.0.0", "v2.1.0.dev1"]


@pytest.mark.asyncio
async def test_etag_304_reapplies_zigbee_type_filter(
    aresponses: ResponsesMockServer,
) -> None:
    etag = 'W/"zb-types"'

    async def first_handler(request):
        assert "If-None-Match" not in request.headers
        return aresponses.Response(
            status=200,
            headers={"Content-Type": "application/json", "ETag": etag},
            text=load_fixture("slzb-06-zb-fw.json"),
        )

    async def second_handler(request):
        assert request.headers.get("If-None-Match") == etag
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", first_handler)
    aresponses.add(FW_HOST, FW_PATH, "GET", second_handler)

    async with FirmwareCatalog() as catalog:
        coord_fw = await catalog.get_firmware_version(
            "any", device="SLZB-Ultima3", mode="zigbee", zb_type=0
        )
        otbr_fw = await catalog.get_firmware_version(
            "any", device="SLZB-Ultima3", mode="zigbee", zb_type=8
        )

    assert len(coord_fw) == 3
    assert {fw.type for fw in coord_fw} == {0}
    assert len(otbr_fw) == 1
    assert {fw.type for fw in otbr_fw} == {2}


class _ConditionalManifestServer:
    """Stateful RFC 9110 conditional-GET server for catalog tests."""

    def __init__(
        self, routes: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[str, str]]
    ) -> None:
        self.routes = routes
        self.requests: list[
            tuple[str, tuple[tuple[str, str], ...], str | None, int]
        ] = []

    async def handler(self, request):
        query_key = tuple(sorted(request.query.items()))
        etag, body = self.routes[(request.path, query_key)]
        inm = request.headers.get("If-None-Match")
        if inm == etag:
            self.requests.append((request.path, query_key, inm, 304))
            return ResponsesMockServer.Response(status=304)
        self.requests.append((request.path, query_key, inm, 200))
        return ResponsesMockServer.Response(
            status=200,
            headers={"Content-Type": "application/json", "ETag": etag},
            text=body,
        )


@pytest.mark.asyncio
async def test_etag_cache_isolation_across_manifest_queries(
    aresponses: ResponsesMockServer,
) -> None:
    def zb_payload(rev: str) -> str:
        return json.dumps(
            [
                {
                    "type": "0",
                    "baud": 115200,
                    "rev": rev,
                    "prod": True,
                    "notes": f"Notes {rev}",
                    "link": f"https://example.invalid/{rev}.gbl",
                }
            ]
        )

    routes: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[str, str]] = {
        (FW_PATH, (("type", "ESP"),)): (
            'W/"esp"',
            '{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        ),
        (FW_PATH, (("type", "ESPs3"),)): (
            'W/"esps3"',
            '{"fw": [{"ver": "v3.0.0", "dev": false}]}',
        ),
        (
            FW_PATH,
            (("device", "27"), ("format", "slzb"), ("idx", "0"), ("type", "ZB")),
        ): ('W/"zb-d27-i0"', zb_payload("20250101")),
        (
            FW_PATH,
            (("device", "1"), ("format", "slzb"), ("idx", "0"), ("type", "ZB")),
        ): ('W/"zb-d1-i0"', zb_payload("20250102")),
        (
            FW_PATH,
            (("device", "27"), ("format", "slzb"), ("idx", "1"), ("type", "ZB")),
        ): ('W/"zb-d27-i1"', zb_payload("20250103")),
        (
            FW_PATH,
            (
                ("device", "27"),
                ("format", "slzb"),
                ("hw", "171"),
                ("idx", "0"),
                ("type", "ZB"),
            ),
        ): ('W/"zb-d27-i0-hw"', zb_payload("20250104")),
        (
            FW_PATH,
            (
                ("ch", "0"),
                ("device", "27"),
                ("format", "slzb"),
                ("idx", "0"),
                ("type", "ZB"),
            ),
        ): ('W/"zb-d27-i0-ch"', zb_payload("20250105")),
    }
    server = _ConditionalManifestServer(routes)
    aresponses.add(FW_HOST, FW_PATH, "GET", server.handler, repeat=aresponses.INFINITY)

    queries: list[tuple[dict[str, object], str]] = [
        ({"channel": "any", "mode": "esp32", "u_device": False}, "v1.0.0"),
        ({"channel": "any", "mode": "esp32", "u_device": True}, "v3.0.0"),
        (
            {"channel": "any", "device": "SLZB-Ultima3", "mode": "zigbee", "idx": 0},
            "20250101",
        ),
        (
            {"channel": "any", "device": "SLZB-06M", "mode": "zigbee", "idx": 0},
            "20250102",
        ),
        (
            {"channel": "any", "device": "SLZB-Ultima3", "mode": "zigbee", "idx": 1},
            "20250103",
        ),
        (
            {
                "channel": "any",
                "device": "SLZB-Ultima3",
                "mode": "zigbee",
                "idx": 0,
                "hw": 171,
            },
            "20250104",
        ),
        (
            {
                "channel": "release",
                "device": "SLZB-Ultima3",
                "mode": "zigbee",
                "idx": 0,
            },
            "20250105",
        ),
    ]

    async with FirmwareCatalog() as catalog:
        round1 = [
            await catalog.get_firmware_version(**kwargs)  # type: ignore[arg-type]
            for kwargs, _ in queries
        ]
        round2 = [
            await catalog.get_firmware_version(**kwargs)  # type: ignore[arg-type]
            for kwargs, _ in queries
        ]

    expected_versions = [ver for _, ver in queries]
    assert [[item.ver for item in items] for items in round1] == [
        [v] for v in expected_versions
    ]
    assert round2 == round1

    expected_keys = list(routes.keys())
    assert server.requests[:7] == [(path, q, None, 200) for path, q in expected_keys]
    assert server.requests[7:] == [
        (path, q, routes[(path, q)][0], 304) for path, q in expected_keys
    ]


@pytest.mark.asyncio
async def test_etag_cache_isolation_across_base_urls_and_case_insensitive_device(
    aresponses: ResponsesMockServer,
) -> None:
    routes = {
        ("/ota-a", (("type", "ESP"),)): (
            'W/"url-a"',
            '{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        ),
        ("/ota-b", (("type", "ESP"),)): (
            'W/"url-b"',
            '{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        ),
        (
            "/ota-a",
            (("device", "1"), ("format", "slzb"), ("idx", "0"), ("type", "ZB")),
        ): (
            'W/"zb-case"',
            '[{"type": "0", "baud": 115200, "rev": "20250202", "prod": true}]',
        ),
    }
    server = _ConditionalManifestServer(routes)
    aresponses.add(FW_HOST, "/ota-a", "GET", server.handler, repeat=aresponses.INFINITY)
    aresponses.add(FW_HOST, "/ota-b", "GET", server.handler, repeat=aresponses.INFINITY)

    async with FirmwareCatalog(base_url=f"https://{FW_HOST}/ota-a") as catalog:
        a1 = await catalog.get_firmware_version("any", mode="esp32")
        catalog.base_url = f"https://{FW_HOST}/ota-b"
        b1 = await catalog.get_firmware_version("any", mode="esp32")
        b2 = await catalog.get_firmware_version("any", mode="esp32")
        catalog.base_url = f"https://{FW_HOST}/ota-a"
        a2 = await catalog.get_firmware_version("any", mode="esp32")

        z1 = await catalog.get_firmware_version("any", device="SLZB-06M", mode="zigbee")
        z2 = await catalog.get_firmware_version("any", device="slzb-06m", mode="zigbee")

    assert [fw.ver for fw in a1] == ["v1.0.0"]
    assert [fw.ver for fw in a2] == ["v1.0.0"]
    assert [fw.ver for fw in b1] == ["v2.0.0"]
    assert [fw.ver for fw in b2] == ["v2.0.0"]
    assert [fw.ver for fw in z1] == ["20250202"]
    assert [fw.ver for fw in z2] == ["20250202"]
    assert [(r[0], r[2], r[3]) for r in server.requests] == [
        ("/ota-a", None, 200),
        ("/ota-b", None, 200),
        ("/ota-b", 'W/"url-b"', 304),
        ("/ota-a", 'W/"url-a"', 304),
        ("/ota-a", None, 200),
        ("/ota-a", 'W/"zb-case"', 304),
    ]


@pytest.mark.asyncio
async def test_etag_updates_cache_on_new_200(aresponses: ResponsesMockServer) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v2"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        r2 = await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"', 'W/"v2"']
    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert [fw.ver for fw in r2] == ["v2.0.0"]
    assert [fw.ver for fw in r3] == ["v2.0.0"]


@pytest.mark.asyncio
async def test_etag_refreshed_on_304_response(
    aresponses: ResponsesMockServer,
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304, headers={"ETag": '"v1-strong"'})

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        r2 = await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"', '"v1-strong"']
    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert r2 == r1
    assert r3 == r1


@pytest.mark.asyncio
async def test_etag_caches_empty_zigbee_list(
    aresponses: ResponsesMockServer,
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=200, headers={"ETag": 'W/"empty"'}, text="[]")

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version(
            "release", device="SLZB-06M", mode="zigbee"
        )
        r2 = await catalog.get_firmware_version(
            "release", device="SLZB-06M", mode="zigbee"
        )

    assert seen_etags == [None, 'W/"empty"']
    assert r1 == []
    assert r2 == []


@pytest.mark.asyncio
@pytest.mark.parametrize("second_headers", [{}, {"ETag": "   "}])
async def test_etag_evicted_when_200_omits_or_blanks_etag(
    aresponses: ResponsesMockServer, second_headers: dict[str, str]
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers=second_headers,
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            text='{"fw": [{"ver": "v3.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with FirmwareCatalog() as catalog:
        await catalog.get_firmware_version("any", mode="esp32")
        r2 = await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"', None]
    assert [fw.ver for fw in r2] == ["v2.0.0"]
    assert [fw.ver for fw in r3] == ["v3.0.0"]


@pytest.mark.asyncio
async def test_unexpected_304_without_cache_raises(
    aresponses: ResponsesMockServer,
) -> None:
    aresponses.add(FW_HOST, FW_PATH, "GET", aresponses.Response(status=304))
    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightConnectionError, match="HTTP error 304"):
            await catalog.get_firmware_version("any")


@pytest.mark.asyncio
async def test_invalid_shape_does_not_poison_cache(
    aresponses: ResponsesMockServer,
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=200, headers={"ETag": 'W/"bad"'}, text="{}")

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"good"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)

    async with FirmwareCatalog() as catalog:
        with pytest.raises(SmlightCatalogError, match="Unexpected firmware"):
            await catalog.get_firmware_version("any", mode="esp32")
        res = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, None]
    assert [fw.ver for fw in res] == ["v1.0.0"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "match", "expected_exc"),
    [
        (500, "error", "HTTP error 500", SmlightConnectionError),
        (200, "not-json", "Invalid JSON", SmlightCatalogError),
    ],
)
async def test_transient_failure_preserves_existing_cache(
    aresponses: ResponsesMockServer,
    status: int,
    body: str,
    match: str,
    expected_exc: type[SmlightConnectionError],
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=status, headers={"ETag": 'W/"broken"'}, text=body
        )

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        with pytest.raises(expected_exc, match=match):
            await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"', 'W/"v1"']
    assert r3 == r1


@pytest.mark.asyncio
async def test_cache_mutation_isolation_and_clear_cache(
    aresponses: ResponsesMockServer,
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false, "notes": "Line 1\\nLine 2"}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    async def h4(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v2"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)
    aresponses.add(FW_HOST, FW_PATH, "GET", h4)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        r1[0].ver = "mutated"
        r1[0].notes = "mutated"
        r1.append(Firmware(ver="extra"))

        r2 = await catalog.get_firmware_version("any", mode="esp32")
        assert len(r2) == 1
        assert r2[0].ver == "v1.0.0"
        assert r2[0].notes == "Line 1\n\n* Line 2\n"
        r2.clear()

        r3 = await catalog.get_firmware_version("any", mode="esp32")
        assert [fw.ver for fw in r3] == ["v1.0.0"]

        catalog.clear_cache()
        r4 = await catalog.get_firmware_version("any", mode="esp32")
        assert [fw.ver for fw in r4] == ["v2.0.0"]

    assert seen_etags == [None, 'W/"v1"', 'W/"v1"', None]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "device", "body"),
    [
        ("esp32", None, '{"fw": [123]}'),
        ("esp32", None, '{"fw": [null]}'),
        ("esp32", None, '{"fw": [{"type": "bad"}]}'),
        ("zigbee", "SLZB-06M", '["bad"]'),
        ("zigbee", "SLZB-06M", '[{"baud": "bad"}]'),
    ],
)
async def test_malformed_manifest_item_raises_catalog_error_and_does_not_poison_cache(
    aresponses: ResponsesMockServer, mode: str, device: str | None, body: str
) -> None:
    seen_etags: list[str | None] = []
    good_body = (
        '[{"type": "0", "baud": 115200, "rev": "20250101", "prod": true}]'
        if mode == "zigbee"
        else '{"fw": [{"ver": "v1.0.0", "dev": false}]}'
    )

    async def h_bad(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=200, headers={"ETag": 'W/"bad"'}, text=body)

    async def h_good(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200, headers={"ETag": 'W/"good"'}, text=good_body
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h_bad)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_good)

    async with FirmwareCatalog() as catalog:
        with pytest.raises(
            SmlightCatalogError, match="Unexpected firmware manifest response"
        ) as exc_info:
            await catalog.get_firmware_version("any", mode=mode, device=device)  # type: ignore[arg-type]
        assert isinstance(exc_info.value, SmlightConnectionError)
        res = await catalog.get_firmware_version("any", mode=mode, device=device)  # type: ignore[arg-type]

    assert seen_etags == [None, None]
    assert len(res) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_headers", [{"ETag": 'W/"bad"'}, {}])
async def test_malformed_manifest_item_preserves_warm_cache(
    aresponses: ResponsesMockServer, bad_headers: dict[str, str]
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200, headers=bad_headers, text='{"fw": [123]}'
        )

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        with pytest.raises(SmlightCatalogError, match="Unexpected firmware"):
            await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"', 'W/"v1"']
    assert r3 == r1


@pytest.mark.asyncio
async def test_etag_whitespace_trimmed_and_duplicate_identical_accepted(
    aresponses: ResponsesMockServer,
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers=[("ETag", '  W/"trimmed"  '), ("ETag", 'W/"trimmed"')],
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h2(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h2)

    async with FirmwareCatalog() as catalog:
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        r2 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"trimmed"']
    assert r2 == r1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_headers",
    [
        [("ETag", "*")],
        [("ETag", 'w/"lowercase"')],
        [("ETag", "unquoted")],
        [("ETag", '"a", "b"')],
        [("ETag", '"embedded"quote"')],
        [("ETag", '"' + ("a" * 600) + '"')],
        [("ETag", 'W/"a"'), ("ETag", 'W/"b"')],
        [("ETag", 'W/"a"'), ("ETag", "*")],
    ],
)
async def test_invalid_etag_rejected_on_200_and_304(
    aresponses: ResponsesMockServer, invalid_headers: list[tuple[str, str]]
) -> None:
    seen_etags: list[str | None] = []

    async def h_cold_invalid(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers=invalid_headers,
            text='{"fw": [{"ver": "v0.9.0", "dev": false}]}',
        )

    async def h_warm_valid(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h_304_invalid_etag(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304, headers=invalid_headers)

    async def h_304_check(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    async def h_200_invalid_evicts(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers=invalid_headers,
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    async def h_after_evict(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            text='{"fw": [{"ver": "v3.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h_cold_invalid)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_warm_valid)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_304_invalid_etag)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_304_check)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_200_invalid_evicts)
    aresponses.add(FW_HOST, FW_PATH, "GET", h_after_evict)

    async with FirmwareCatalog() as catalog:
        r0 = await catalog.get_firmware_version("any", mode="esp32")
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        r2 = await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")
        r4 = await catalog.get_firmware_version("any", mode="esp32")
        r5 = await catalog.get_firmware_version("any", mode="esp32")

    assert [fw.ver for fw in r0] == ["v0.9.0"]
    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert [fw.ver for fw in r2] == ["v1.0.0"]
    assert [fw.ver for fw in r3] == ["v1.0.0"]
    assert [fw.ver for fw in r4] == ["v2.0.0"]
    assert [fw.ver for fw in r5] == ["v3.0.0"]
    assert seen_etags == [None, None, 'W/"v1"', 'W/"v1"', 'W/"v1"', None]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_etag", [b'"a\x7fb"', b'"tag\xe9"'])
async def test_raw_tcp_control_char_and_obs_text_etag_do_not_brick_catalog(
    raw_etag: bytes,
) -> None:
    step = 0
    seen_requests: list[bytes] = []

    async def handle_client(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal step
        try:
            req = await reader.readuntil(b"\r\n\r\n")
            seen_requests.append(req)
            step += 1
            if step == 1:
                body = b'{"fw": [{"ver": "v1.0.0", "dev": false}]}'
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"ETag: " + raw_etag + b"\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
            else:
                body = b'{"fw": [{"ver": "v2.0.0", "dev": false}]}'
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
            writer.write(resp)
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with ClientSession() as session:
            catalog = FirmwareCatalog(
                session=session, base_url=f"http://127.0.0.1:{port}/ota"
            )
            r1 = await catalog.get_firmware_version("any", mode="esp32")
            r2 = await catalog.get_firmware_version("any", mode="esp32")
    finally:
        server.close()
        await server.wait_closed()

    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert [fw.ver for fw in r2] == ["v2.0.0"]
    assert len(seen_requests) == 2
    assert b"If-None-Match" not in seen_requests[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "expected_exc"),
    [
        ("truncated", SmlightConnectionError),
        ("invalid_utf8", SmlightCatalogError),
    ],
)
async def test_raw_tcp_truncated_body_and_invalid_utf8_preserve_cache(
    mode: str, expected_exc: type[SmlightConnectionError]
) -> None:
    step = 0
    seen_requests: list[bytes] = []

    async def handle_client(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal step
        try:
            req = await reader.readuntil(b"\r\n\r\n")
            seen_requests.append(req)
            step += 1
            if step == 1:
                body = b'{"fw": [{"ver": "v1.0.0", "dev": false}]}'
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b'ETag: W/"v1"\r\n'
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
            elif step == 2:
                if mode == "truncated":
                    resp = (
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        b'ETag: W/"broken"\r\n'
                        b"Content-Length: 100\r\n"
                        b"Connection: close\r\n\r\n"
                        b'{"fw": [{"'
                    )
                else:
                    resp = (
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        b'ETag: W/"broken"\r\n'
                        b"Content-Length: 4\r\n"
                        b"Connection: close\r\n\r\n"
                        b"\xff\xfe\xfd\xfc"
                    )
            else:
                resp = b"HTTP/1.1 304 Not Modified\r\nConnection: close\r\n\r\n"
            writer.write(resp)
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with ClientSession() as session:
            catalog = FirmwareCatalog(
                session=session, base_url=f"http://127.0.0.1:{port}/ota"
            )
            r1 = await catalog.get_firmware_version("any", mode="esp32")
            with pytest.raises(expected_exc):
                await catalog.get_firmware_version("any", mode="esp32")
            r3 = await catalog.get_firmware_version("any", mode="esp32")
    finally:
        server.close()
        await server.wait_closed()

    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert r3 == r1
    assert len(seen_requests) == 3
    assert b'If-None-Match: W/"v1"' in seen_requests[2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transport_err",
    [ClientConnectionError("reset"), TimeoutError("timed out")],
)
async def test_transient_transport_error_preserves_existing_cache(
    aresponses: ResponsesMockServer, transport_err: Exception
) -> None:
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def h3(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", h3)

    async with ClientSession() as session:
        catalog = FirmwareCatalog(session=session)
        r1 = await catalog.get_firmware_version("any", mode="esp32")
        with patch.object(session, "get", side_effect=transport_err):
            with pytest.raises(SmlightConnectionError, match="Connection failed"):
                await catalog.get_firmware_version("any", mode="esp32")
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert seen_etags == [None, 'W/"v1"']
    assert r3 == r1


@pytest.mark.asyncio
async def test_clear_cache_during_inflight_200_does_not_resurrect_cache(
    aresponses: ResponsesMockServer,
) -> None:
    entered = asyncio.Event()
    proceed = asyncio.Event()
    seen_etags: list[str | None] = []

    async def slow_200(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        entered.set()
        await proceed.wait()
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"stale"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def after_clear(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"fresh"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", slow_200)
    aresponses.add(FW_HOST, FW_PATH, "GET", after_clear)

    async with FirmwareCatalog() as catalog:
        task = asyncio.create_task(catalog.get_firmware_version("any", mode="esp32"))
        await entered.wait()
        catalog.clear_cache()
        proceed.set()
        r1 = await task
        r2 = await catalog.get_firmware_version("any", mode="esp32")

    assert [fw.ver for fw in r1] == ["v1.0.0"]
    assert [fw.ver for fw in r2] == ["v2.0.0"]
    assert seen_etags == [None, None]


@pytest.mark.asyncio
async def test_clear_cache_during_inflight_304_does_not_resurrect_cache(
    aresponses: ResponsesMockServer,
) -> None:
    entered = asyncio.Event()
    proceed = asyncio.Event()
    seen_etags: list[str | None] = []

    async def h1(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def slow_304(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        entered.set()
        await proceed.wait()
        return aresponses.Response(status=304, headers={"ETag": 'W/"v1-refreshed"'})

    async def after_clear(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v2"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    aresponses.add(FW_HOST, FW_PATH, "GET", h1)
    aresponses.add(FW_HOST, FW_PATH, "GET", slow_304)
    aresponses.add(FW_HOST, FW_PATH, "GET", after_clear)

    async with FirmwareCatalog() as catalog:
        await catalog.get_firmware_version("any", mode="esp32")
        task = asyncio.create_task(catalog.get_firmware_version("any", mode="esp32"))
        await entered.wait()
        catalog.clear_cache()
        proceed.set()
        r2 = await task
        r3 = await catalog.get_firmware_version("any", mode="esp32")

    assert [fw.ver for fw in r2] == ["v1.0.0"]
    assert [fw.ver for fw in r3] == ["v2.0.0"]
    assert seen_etags == [None, 'W/"v1"', None]


@pytest.mark.asyncio
async def test_stale_200_finishing_after_newer_200_does_not_overwrite_cache(
    aresponses: ResponsesMockServer,
) -> None:
    slow_entered = asyncio.Event()
    slow_proceed = asyncio.Event()
    seen_etags: list[str | None] = []

    async def slow_200(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        slow_entered.set()
        await slow_proceed.wait()
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def fast_200(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v2"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    async def verify_304(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", slow_200)
    aresponses.add(FW_HOST, FW_PATH, "GET", fast_200)
    aresponses.add(FW_HOST, FW_PATH, "GET", verify_304)

    async with FirmwareCatalog() as catalog:
        slow_task = asyncio.create_task(
            catalog.get_firmware_version("any", mode="esp32")
        )
        await slow_entered.wait()
        fast_res = await catalog.get_firmware_version("any", mode="esp32")
        slow_proceed.set()
        slow_res = await slow_task
        cached_res = await catalog.get_firmware_version("any", mode="esp32")

    assert [fw.ver for fw in slow_res] == ["v1.0.0"]
    assert [fw.ver for fw in fast_res] == ["v2.0.0"]
    assert [fw.ver for fw in cached_res] == ["v2.0.0"]
    assert seen_etags == [None, None, 'W/"v2"']


@pytest.mark.asyncio
async def test_stale_304_etag_refresh_after_newer_200_does_not_overwrite_cache(
    aresponses: ResponsesMockServer,
) -> None:
    slow_entered = asyncio.Event()
    slow_proceed = asyncio.Event()
    seen_etags: list[str | None] = []

    async def initial_200(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v1"'},
            text='{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        )

    async def slow_304(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        slow_entered.set()
        await slow_proceed.wait()
        return aresponses.Response(status=304, headers={"ETag": '"v1-strong"'})

    async def newer_200(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(
            status=200,
            headers={"ETag": 'W/"v2"'},
            text='{"fw": [{"ver": "v2.0.0", "dev": false}]}',
        )

    async def verify_304(request):
        seen_etags.append(request.headers.get("If-None-Match"))
        return aresponses.Response(status=304)

    aresponses.add(FW_HOST, FW_PATH, "GET", initial_200)
    aresponses.add(FW_HOST, FW_PATH, "GET", slow_304)
    aresponses.add(FW_HOST, FW_PATH, "GET", newer_200)
    aresponses.add(FW_HOST, FW_PATH, "GET", verify_304)

    async with FirmwareCatalog() as catalog:
        await catalog.get_firmware_version("any", mode="esp32")
        slow_task = asyncio.create_task(
            catalog.get_firmware_version("any", mode="esp32")
        )
        await slow_entered.wait()
        newer_res = await catalog.get_firmware_version("any", mode="esp32")
        slow_proceed.set()
        stale_res = await slow_task
        cached_res = await catalog.get_firmware_version("any", mode="esp32")

    assert [fw.ver for fw in newer_res] == ["v2.0.0"]
    assert [fw.ver for fw in stale_res] == ["v1.0.0"]
    assert [fw.ver for fw in cached_res] == ["v2.0.0"]
    assert seen_etags == [None, 'W/"v1"', 'W/"v1"', 'W/"v2"']


@pytest.mark.asyncio
async def test_lru_cache_bound_and_validation(
    aresponses: ResponsesMockServer,
) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        FirmwareCatalog(max_cache_entries=-1)

    routes: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[str, str]] = {
        (FW_PATH, (("type", "ESP"),)): (
            'W/"esp"',
            '{"fw": [{"ver": "v1.0.0", "dev": false}]}',
        ),
        (
            FW_PATH,
            (("device", "1"), ("format", "slzb"), ("idx", "0"), ("type", "ZB")),
        ): (
            'W/"zb-0"',
            '[{"type": "0", "baud": 115200, "rev": "20250100", "prod": true}]',
        ),
        (
            FW_PATH,
            (("device", "1"), ("format", "slzb"), ("idx", "1"), ("type", "ZB")),
        ): (
            'W/"zb-1"',
            '[{"type": "0", "baud": 115200, "rev": "20250101", "prod": true}]',
        ),
        (
            FW_PATH,
            (("device", "1"), ("format", "slzb"), ("idx", "2"), ("type", "ZB")),
        ): (
            'W/"zb-2"',
            '[{"type": "0", "baud": 115200, "rev": "20250102", "prod": true}]',
        ),
    }
    server = _ConditionalManifestServer(routes)
    aresponses.add(FW_HOST, FW_PATH, "GET", server.handler, repeat=aresponses.INFINITY)

    async with FirmwareCatalog(max_cache_entries=0) as zero_cache:
        await zero_cache.get_firmware_version("any", mode="esp32")
        await zero_cache.get_firmware_version("any", mode="esp32")

    assert [(r[2], r[3]) for r in server.requests] == [(None, 200), (None, 200)]
    server.requests.clear()

    async with FirmwareCatalog(max_cache_entries=2) as bounded:
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=0
        )
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=1
        )
        # Touch idx=0 so idx=1 becomes least recently used
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=0
        )
        # Insert idx=2, evicting idx=1
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=2
        )

        # idx=0 and idx=2 must hit 304; idx=1 must miss with If-None-Match=None
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=0
        )
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=2
        )
        await bounded.get_firmware_version(
            "any", device="SLZB-06M", mode="zigbee", idx=1
        )

    assert [(dict(r[1])["idx"], r[2], r[3]) for r in server.requests] == [
        ("0", None, 200),
        ("1", None, 200),
        ("0", 'W/"zb-0"', 304),
        ("2", None, 200),
        ("0", 'W/"zb-0"', 304),
        ("2", 'W/"zb-2"', 304),
        ("1", None, 200),
    ]
