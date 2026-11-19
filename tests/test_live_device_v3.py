"""API v3 against a real device or the firmware's mock (``webui/mock/server.mjs``): reads only.

    PYSMLIGHT_V3_HOST=192.168.1.13 pytest tests/test_live_device_v3.py
    PYSMLIGHT_V3_HOST=127.0.0.1:8090 pytest tests/test_live_device_v3.py   # the mock

``PYSMLIGHT_V3_USER`` / ``PYSMLIGHT_V3_PASSWORD``: the web sign-in, when the device has a password.
Nothing is changed on the device (no PATCH, no command); the client takes one WebSocket slot for a
moment and signs out at the end.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
import re

from aiohttp import ClientSession
import pytest

from pysmlight import Api3, detect_api_version

HOST = os.environ.get("PYSMLIGHT_V3_HOST")
USER = os.environ.get("PYSMLIGHT_V3_USER")
PASSWORD = os.environ.get("PYSMLIGHT_V3_PASSWORD")

pytestmark = pytest.mark.skipif(not HOST, reason="PYSMLIGHT_V3_HOST: no device to read")

# the resources every model has, then those of its flags (CLAUDE.md "Model Rules in the Web UI")
ALWAYS = (
    "system",
    "auth",
    "general",
    "ui",
    "dashboard",
    "time",
    "leds",
    "security",
    "syslog",
    "updates",
    "ota",
    "network",
    "internet",
    "ddns",
    "bridge",
    "vpn",
    "mqtt",
    "radios",
    "radioflash",
    "radiotools",
    "zhb",
    "scripts",
    "whatsnew",
    "feedback",
    "devtools",
)
BY_FLAG = {
    "u": ("integrations", "apps", "ai", "portforward"),
    "usb": ("usb",),
    "ult": ("ir", "audio", "ambilight", "addons"),
    "lte": ("lte",),
    "otbr": ("otbr", "otbrcli"),
    "rr": ("remoterouter",),
    "zhb": ("zhbdevices", "zhbgroups", "zhbmap", "zhbsettings", "zhbbackup"),
    "rf": ("rf",),
    "ble": ("ble",),
    "can": ("can",),
}


@pytest.fixture
async def api() -> AsyncIterator[Api3]:
    assert HOST is not None
    client = Api3(HOST, user=USER, password=PASSWORD)
    if USER is not None and PASSWORD is not None:
        await client.authenticate(USER, PASSWORD)
    try:
        yield client
    finally:
        await client.close()


async def test_detect_and_health(api: Api3) -> None:
    assert HOST is not None
    async with ClientSession() as session:
        assert await detect_api_version(HOST, session) == 3
    health = await api.health()
    assert health["ok"] is True
    assert re.match(r"^v\d+\.\d+\.\d+", health["fw"])


async def test_info_and_sensors(api: Api3) -> None:
    system = await api.system.get()
    info = await api.get_info()
    assert info.sw_version == system["fw"]
    assert info.model is not None
    assert info.MAC is not None and re.fullmatch(
        r"([0-9A-F]{2}:){5}[0-9A-F]{2}", info.MAC
    )
    assert len(info.radios) == max(1, system["radios"]) or "Ultima" in system["model"]
    sensors = await api.get_sensors()
    assert sensors.uptime >= system["uptimeMs"] // 1000
    assert info.ram_total is not None and sensors.ram_usage is not None
    assert 0 < sensors.ram_usage < info.ram_total


async def test_every_resource_of_the_model(api: Api3) -> None:
    system = await api.system.get()
    names = list(ALWAYS)
    for flag, resources in BY_FLAG.items():
        if system["flags"].get(flag):
            names.extend(resources)
    for name in names:
        state = await api.raw("GET", f"/api/v3/{name}")
        assert isinstance(state, dict), name


async def test_live_link(api: Api3) -> None:
    system = await api.system.get()
    api.live.track("system")
    fetched = asyncio.Event()
    api.live.on_resync(fetched.set)  # after the hello: the tracked states fetched
    await api.live.start()
    async with asyncio.timeout(10):
        await fetched.wait()
    web = system["web"]
    # an API client's slot on S3 (apiMax 1); the windows' slots elsewhere
    assert api.live.max_sessions == (web.get("apiMax") or web["maxSessions"])
    state = api.live.state("system")
    assert state is not None and state["model"] == system["model"]
