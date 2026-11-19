"""Exceptions for pysmlight"""

from __future__ import annotations

from typing import Any


class SmlightError(Exception):
    """Generic SMLIGHT exception."""


class SmlightConnectionError(SmlightError):
    """SMLIGHT connection exception."""


class SmlightCatalogError(SmlightConnectionError, ValueError):
    """SMLIGHT firmware catalog validation or lookup exception."""


class SmlightAuthError(SmlightError):
    """SMLIGHT authentication exception."""


class SmlightApiError(SmlightError):
    """An API v3 request the device refused.

    The device answers a refusal with a real status code and
    ``{"error": {"code", "field"?, "message"?}}`` (``docs/design/web-api-v3.md``).
    ``data`` is the whole answer: some carry more (a radio's crash dump: ``telemetry``).
    """

    def __init__(
        self,
        status: int,
        code: str | None,
        *,
        field: str | None = None,
        message: str | None = None,
        data: Any = None,
    ) -> None:
        self.status = status
        self.code = code
        self.field = field
        self.message = message
        self.data = data
        text = f"HTTP {status}"
        if code:
            text += f" {code}"
        if field:
            text += f" ({field})"
        if message:
            text += f": {message}"
        super().__init__(text)


class SmlightApiAuthError(SmlightApiError, SmlightAuthError):
    """API v3: not signed in, wrong credentials or too many attempts (401, 429)."""
