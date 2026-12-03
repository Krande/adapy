"""Advertised plugin-access gates (migration 063): which simulation provider, or backend plugin, a
worker said belongs to which scope-gated plugin -- remembered after the worker is gone.

Stores and answers only. When such a row counts, beside the bindings and what is declared in code,
is :func:`ada.comms.rest.plugin_access.gates_for`; when one is written is
:class:`ada.comms.rest.plugin_access.GateAdvertisementRecorder`.
"""

from __future__ import annotations

from typing import Optional

import asyncpg

#: The kinds of id a row names: the keys of the bindings setting.
KINDS = ("simulation_providers", "plugin_jobs")

_COLUMNS = "kind, ident, gate, first_seen, last_seen, advertised_by, worker_pool"


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _row(r) -> dict:
    return {
        "kind": r["kind"],
        "ident": r["ident"],
        "gate": r["gate"],
        "first_seen": _iso(r["first_seen"]),
        "last_seen": _iso(r["last_seen"]),
        "advertised_by": r["advertised_by"],
        "worker_pool": r["worker_pool"],
    }


async def upsert_advertised_gate(
    pool: asyncpg.Pool,
    *,
    kind: str,
    ident: str,
    gate: str,
    advertised_by: Optional[str] = None,
    worker_pool: Optional[str] = None,
) -> None:
    """Remember that ``ident`` (of ``kind``) was advertised under ``gate``, now. A row whose gate
    changes starts over (``first_seen`` is the time this gate was first seen for it)."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    await pool.execute(
        """
        INSERT INTO plugin_gate_advertisements (kind, ident, gate, advertised_by, worker_pool)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (kind, ident) DO UPDATE SET
            first_seen = CASE WHEN plugin_gate_advertisements.gate = EXCLUDED.gate
                              THEN plugin_gate_advertisements.first_seen ELSE NOW() END,
            gate = EXCLUDED.gate,
            last_seen = NOW(),
            advertised_by = EXCLUDED.advertised_by,
            worker_pool = EXCLUDED.worker_pool
        """,
        kind,
        ident,
        gate,
        advertised_by,
        worker_pool,
    )


async def list_advertised_gates(pool: asyncpg.Pool) -> list[dict]:
    """Every remembered row, by kind then id."""
    rows = await pool.fetch(f"SELECT {_COLUMNS} FROM plugin_gate_advertisements ORDER BY kind, ident")
    return [_row(r) for r in rows]


async def delete_advertised_gate(pool: asyncpg.Pool, *, kind: str, ident: str) -> bool:
    """Forget the row for (kind, ident). True when there was one."""
    status = await pool.execute("DELETE FROM plugin_gate_advertisements WHERE kind = $1 AND ident = $2", kind, ident)
    return status.endswith(" 1")
