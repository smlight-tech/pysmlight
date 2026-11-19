"""API v3 of SLZB-OS (firmware v3.x): REST resources, the live WebSocket, and the methods of
API v2's :class:`pysmlight.Api2` on top of it."""

from .client import ActionsV3, Api3, detect_api_version
from .compat import info_from_v3, sensors_from_v3
from .live import LiveClient, LiveRefused, merge
from .transport import RawResponse, Transport, digest_response

__all__ = [
    "ActionsV3",
    "Api3",
    "LiveClient",
    "LiveRefused",
    "RawResponse",
    "Transport",
    "detect_api_version",
    "digest_response",
    "info_from_v3",
    "merge",
    "sensors_from_v3",
]
