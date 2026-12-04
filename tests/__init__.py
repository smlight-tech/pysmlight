"""Asynchronous Python client for SMLIGHT Coordinators."""

import json
from pathlib import Path
from typing import Any


def load_fixture(filename: str) -> str:
    """Load a fixture."""
    path = Path(__file__).parent / "fixtures" / filename
    return path.read_text()


def zb_v3(lists: dict[int, str | list[dict[str, Any]]], device: str = "0") -> str:
    """An answer v3 of the update server: radio idx -> its firmware list (a fixture file or the entries)."""
    radios = [
        {
            "idx": idx,
            "radio": f"r{idx}",
            "chip": None,
            "fw": json.loads(load_fixture(fw)) if isinstance(fw, str) else fw,
        }
        for idx, fw in lists.items()
    ]
    return json.dumps({"v": 3, "device": device, "hw": None, "radios": radios})
