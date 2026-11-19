"""Fixtures of the API v3 tests."""

from collections.abc import AsyncIterator

import pytest

from .v3_device import FakeDevice


@pytest.fixture
async def fake() -> AsyncIterator[FakeDevice]:
    """A fake device on 127.0.0.1, its own for each test."""
    device = await FakeDevice().start()
    try:
        yield device
    finally:
        await device.close()
