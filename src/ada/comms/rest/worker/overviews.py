"""The overviews a worker makes of the collections it publishes (``..collection_overview``): with how
much memory, and when those that were put off get their turn.
"""

from __future__ import annotations

import pathlib

from ada.config import logger

from ..collection_overview import OverviewMaker
from ..load_budget import ASSET_BUDGET, MemoryBudget
from .memory import _trim_parent_memory
from .pools import _JobSlots, _max_concurrent_jobs

#: Beside other jobs of this worker, of its memory limit: a conversion may take 85 % of it
#: (``subprocess_convert``), and the worker itself needs some.
_SHARE_BESIDE_JOBS = 0.05

_CGROUP = pathlib.Path("/sys/fs/cgroup")
_MEMINFO = pathlib.Path("/proc/meminfo")


def _memory() -> tuple[int | None, int | None]:
    """``(limit, free)`` of the container in bytes, page cache counted as free; without a limit
    ``(None, what the machine has available)``. None for what cannot be read."""
    for limit_at, used_at, cache in (
        ("memory.max", "memory.current", "inactive_file"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes", "total_inactive_file"),
    ):
        try:
            limit = int((_CGROUP / limit_at).read_text())  # "max" is no number
            if limit > 1 << 50:  # how the first cgroups say "no limit"
                continue
            used = int((_CGROUP / used_at).read_text())
            stat = (_CGROUP / limit_at).with_name("memory.stat").read_text().split()
            return limit, limit - used + int(dict(zip(stat[::2], stat[1::2])).get(cache, 0))
        except (OSError, ValueError):
            continue
    try:
        for line in _MEMINFO.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return None, int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None, None


def overview_budget() -> MemoryBudget:
    """The budget of one overview: what the server may use for all of them
    (``ADA_ASSET_MEMORY_BYTES``), but at most half of what is free now, and a small share of the limit
    on a worker that runs several jobs at once: the others may still grow."""
    total = ASSET_BUDGET.total
    limit, free = _memory()
    if free is not None:
        total = min(total, max(0, free // 2))
    if limit is not None and _max_concurrent_jobs() > 1:
        total = min(total, int(limit * _SHARE_BESIDE_JOBS))
    return MemoryBudget(total, aside=ASSET_BUDGET.aside)


_maker: OverviewMaker | None = None


def overview_maker(storage) -> OverviewMaker:
    """This worker's maker: one, so that what it put off is remembered between jobs."""
    global _maker
    if _maker is None or _maker.storage is not storage:
        _maker = OverviewMaker(storage, overview_budget)
    return _maker


def start_due_overview(maker: OverviewMaker, slots: _JobSlots, *, idle: bool) -> bool:
    """Give an overview that was put off a job slot, when one is free: at once on an ``idle`` worker
    (no message waits), else only when it is overdue. In a slot, it never runs beside more than the
    worker's jobs in flight allow."""
    if not slots.free or not maker.due(idle=idle):
        return False

    async def make() -> None:
        try:
            await maker.make_due()
        finally:
            _trim_parent_memory()

    slots.start(make(), name="overview")
    return True


def log_unmade(maker: OverviewMaker) -> None:
    if maker.waiting:
        logger.info("worker: stopped before %d overview(s) were made; the server makes them", maker.waiting)
