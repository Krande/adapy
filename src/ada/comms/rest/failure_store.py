"""Where the server's own failures are kept: Postgres when there is one, else a small file.

The file is ``_server/failures.json`` at the storage's root, outside every scope
(:meth:`Storage.get_server_state`), so no file route can name it. It keeps the
:data:`FILE_ROWS_MAX` failures seen last. One process writes it: a server without a database is a
single one.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Protocol

from ada.config import logger

from . import db as db_module
from .failures import Failure
from .storage import Storage

FAILURES_FILE = "failures.json"
FILE_ROWS_MAX = 200


class FailureStore(Protocol):
    kind: str

    async def add(self, batch: list[Failure]) -> None: ...

    async def list(self) -> list[dict]: ...


class PgFailureStore:
    kind = "database"

    def __init__(self, pool) -> None:
        self._pool = pool

    async def add(self, batch: list[Failure]) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await db_module.add_failures(conn, batch)

    async def list(self) -> list[dict]:
        return await db_module.list_failures(self._pool)


def _row(f: Failure) -> dict:
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in asdict(f).items()}


class FileFailureStore:
    kind = "file"

    def __init__(self, storage: Storage) -> None:
        self._storage = storage
        self._lock = asyncio.Lock()

    async def _read(self) -> dict[str, dict]:
        data = await self._storage.get_server_state(FAILURES_FILE)
        if data is None:
            return {}
        try:
            return {row["fp"]: row for row in json.loads(data)["failures"]}
        except (ValueError, KeyError, TypeError):
            logger.warning("failures: the file of failures is unreadable; starting a new one")
            return {}

    async def _write(self, rows: dict[str, dict]) -> None:
        kept = sorted(rows.values(), key=lambda r: r["last_seen"], reverse=True)[:FILE_ROWS_MAX]
        await self._storage.put_server_state(FAILURES_FILE, json.dumps({"failures": kept}).encode())

    async def add(self, batch: list[Failure]) -> None:
        async with self._lock:
            rows = await self._read()
            for f in batch:
                new, old = _row(f), rows.get(f.fp)
                if old is not None:
                    new["count"] += old["count"]
                    new["users"] += old["users"]
                    new["first_seen"] = min(old["first_seen"], new["first_seen"])
                    new["last_seen"] = max(old["last_seen"], new["last_seen"])
                    for name in ("instance", "rss_kb", "in_flight"):
                        new[name] = old.get(name) if new[name] is None else new[name]
                rows[f.fp] = new
            await self._write(rows)

    async def take_back(self, fp: str) -> None:
        """Count one less: a death that was none."""
        async with self._lock:
            rows = await self._read()
            if fp in rows:
                rows[fp]["count"] -= 1
                if rows[fp]["count"] <= 0:
                    del rows[fp]
                await self._write(rows)

    async def list(self) -> list[dict]:
        rows = await self._read()
        return sorted(rows.values(), key=lambda r: r["last_seen"], reverse=True)


def failure_store(pool, storage: Storage) -> FailureStore:
    return PgFailureStore(pool) if pool is not None else FileFailureStore(storage)
