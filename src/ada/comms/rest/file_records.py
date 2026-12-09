"""Reading one JSON record of a storage-file store (procedural models, catalogs).

A record that is not there is absent. A record that is there but cannot be read is not absent:
treated as absent, a corrupt ``model.json`` vanished from its listing without a word, and its name
or slug was free for a new record to take. So only a missing file reads as None here; a file that
is not a JSON object raises :class:`UnreadableRecord`, and a storage failure propagates.

Stdlib-only at import: the slim API image runs the file stores.
"""

from __future__ import annotations

import json
from typing import Any


class UnreadableRecord(RuntimeError):
    """A record file that exists but is not a JSON object."""

    def __init__(self, key: str, why: str) -> None:
        super().__init__(f"{key}: {why}")
        self.key = key


async def read_record(storage: Any, scope: Any, key: str) -> dict | None:
    """The record at ``key``; None when there is no such file."""
    try:
        raw = await storage.get_bytes(scope, key)
    except FileNotFoundError:
        return None
    try:
        record = json.loads(raw)
    except ValueError as exc:
        raise UnreadableRecord(key, "not JSON") from exc
    if not isinstance(record, dict):
        raise UnreadableRecord(key, f"a JSON {type(record).__name__}, not an object")
    return record


__all__ = ["UnreadableRecord", "read_record"]
