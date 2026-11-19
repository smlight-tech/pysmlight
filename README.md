# PySMLIGHT - SLZB-06x

A python library for controlling SMLIGHT SLZB-06 network coordinators

## API v2 and API v3

SLZB-OS v3 has two APIs: API v2 (`/ha_info`, `/ha_sensors`, `/api2`, the SSE events of port 81),
which `Api2` uses and every firmware keeps, and API v3 (`/api/v3/...` and the WebSocket
`/api/v3/ws`), the API of the v3 web UI, which `Api3` uses. `Api2` is unchanged.

```python
from aiohttp import ClientSession
from pysmlight import Api2, Api3, detect_api_version

async with ClientSession() as session:
    if await detect_api_version(host, session) == 3:
        api = Api3(host, session=session, user="admin", password="...")  # credentials: only with a web password
    else:
        api = Api2(host, session=session)
```

### The methods of Api2 on API v3

`Api3` has the methods of `Api2` with the same arguments and results, made of the v3 resources:
`check_auth_needed()`, `authenticate()`, `get_info()` → `Info`, `get_sensors()` → `Sensors`,
`cmds.reboot()` / `zb_restart()` / `zb_bootloader()` / `zb_router()`, `set_cmd()`, `fw_update()`,
`set_toggle()`, `set_ble_proxy()`, `set_fw_channel()`, `get_firmware_version()`, `scan_wifi()`,
`actions.ambilight()` / `get_ir_code()` / `send_ir_code()` / `buzzer()`.
The settings events of `sseClient` come from the WebSocket: `api.live.register_settings_cb()` and
`api.live.register_page_cb()` give the same `SettingsEvent` / changes as `SAVE_PARAMS`.

Differences (`pysmlight/v3/compat.py`): no `zb_temp` (API v2 sent an estimate made of the ESP32's
temperature); a refused request raises `SmlightApiError` (status, `code`, `field`) instead of
returning `False`; `scan_wifi()` calls back with the v3 result `{"networks": [...]}` and needs the
live link; `set_ble_proxy()` restarts the device only when the change needs it.

### Every resource

Each area of the API is an attribute, every route a method (`pysmlight/v3/resources.py`):

```python
await api.leds.patch(nightMode={"enabled": True, "start": 22, "end": 7})  # the API's own field names
await api.radios.flash(1, url, "coordinator", erase_nvm=False)            # radios numbered 1..3
await api.zhb.permit_join(120)
await api.scripts.write("hello.be", 'print("hi")')
text = await api.logs.text()
backup = await api.backup.download()                                        # RawResponse: body, filename
await api.raw("GET", "/api/v3/zhbmap")                                     # any route by its path
```

A refusal raises `pysmlight.exceptions.SmlightApiError`; 401 / 429 `too_many_attempts` raise
`SmlightApiAuthError` (also a `SmlightAuthError`). With credentials the client signs in on the first
401 and again when the session ended (the device keeps 6 sessions for 7 days of idle time);
`api.session_token` and `Api3(..., session_token=...)` keep a session over restarts, `close()` ends
the session it signed in (`close(logout=False)` keeps it).

### Live data

```python
api.live.track("system")                                   # fetched on every (re)connect, pushes merged
api.live.subscribe("zhbevents", lambda data, origin: ...)  # every push of a resource / event stream
await api.live.start()                                     # reconnects with a backoff until stop()
api.live.state("system")["temp"]
```

The device pushes a resource whenever it changes, whoever changed it. A client without an Origin
header has a WebSocket slot of its own on ESP32-S3 models (`system.web.apiMax`); on the classic
ESP32 it takes one of the two browser windows' slots.

## Tests

`pytest` runs the tests against a fake device on localhost. `tests/test_v3_operations.py` checks
that every operation of the firmware's OpenAPI description has a method
(`tests/fixtures/v3/operations.txt`, made by `scripts/v3_operations.py`).
`PYSMLIGHT_V3_HOST=<host[:port]> pytest tests/test_live_device_v3.py` reads a real device or the
firmware's mock (`webui/mock/server.mjs`); it changes nothing (`PYSMLIGHT_V3_USER` /
`PYSMLIGHT_V3_PASSWORD` with a web password).
