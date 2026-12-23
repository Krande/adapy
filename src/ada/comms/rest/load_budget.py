"""What a process may hold in memory of large stored documents: ONE budget, in bytes.

A limit inside one request does not bound a process, and a count of requests does not bound bytes.
So everything large the asset routes hold is charged to one :class:`MemoryBudget`, shared by every
request, scope and user:

* what is being read and parsed: RESERVED before the read, from the size in storage;
* what the caches keep, by its size in memory: charged to the object itself, for as long as it lives
  -- also when a request still uses it after its cache gave it up;
* response bodies on their way to a client.

Room is made by giving up kept objects, least recently used first. Work that still does not fit waits
its turn (``urgent`` work, a tree a user is opening, ahead of the rest) for a bounded time, then gets
:class:`Overloaded`: a 503 with ``Retry-After``. What can never fit gets :class:`TooLarge`, a 413:
trying again would not help.

No deadlock: a request never waits for room while it holds some (``reserve`` once, for all of it).

:class:`SharedWork` lets equal requests share one computation, and drops one nobody waits for any
more if it has not started. One that has started finishes, and holds its reservation until then.
"""

from __future__ import annotations

import asyncio
import gc
import heapq
import os
import threading
import time
import weakref
import zlib
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Hashable

from fastapi import HTTPException

__all__ = [
    "ASSET_BUDGET",
    "MemoryBudget",
    "Overloaded",
    "ProcessGate",
    "Reservation",
    "SharedWork",
    "TooLarge",
    "Underestimated",
    "Work",
    "in_thread",
    "read_decoded",
    "while_connected",
]


class Overloaded(HTTPException):
    """503 with ``Retry-After``: the process has more waiting than it will get to soon."""

    def __init__(self, what: str, retry_after: int) -> None:
        super().__init__(
            status_code=503,
            detail=f"{what}; try again in {retry_after} s",
            headers={"Retry-After": str(retry_after)},
        )


class TooLarge(HTTPException):
    """413: more than one piece of work may take of the budget. Not a 503, which a client tries again."""

    def __init__(self, needed: int, total: int, what: str = "this document") -> None:
        super().__init__(
            status_code=413,
            detail=(
                f"{what} is too large for this server: it takes about {max(1, needed >> 20)} MB of memory to read, "
                f"and {total >> 20} MB is the most the server may use for it"
            ),
        )


class Underestimated(Exception):
    """The work needs more than it reserved. Reserve again, for more."""

    def __init__(self, needed: int) -> None:
        super().__init__(needed)
        self.needed = needed


class Reservation:
    """Bytes of the budget held by one piece of work."""

    __slots__ = ("budget", "cost")

    def __init__(self, budget: "MemoryBudget", cost: int) -> None:
        self.budget, self.cost = budget, cost

    def need(self, bytes_: int) -> None:
        """Checks that the work may use this much (also from another thread)."""
        if bytes_ > self.cost:
            raise Underestimated(bytes_)

    def hand_over(self, obj: Any, bytes_: int) -> None:
        """Charge ``obj`` its ``bytes_`` from now until it is gone, out of this reservation."""
        self.budget.charge(obj, bytes_)
        moved = min(bytes_, self.cost)
        self.cost -= moved
        self.budget._release(moved)


class MemoryBudget:
    #: Work up to this size does not queue, while the budget is exceeded by no more than a sixteenth.
    SMALL = 256 * 1024

    def __init__(
        self, total: int, *, aside: float = 0.0, max_waiting: int | None = None, max_wait_s: float | None = None
    ) -> None:
        self.total = total
        self.aside = aside
        self.max_waiting = max_waiting
        self.max_wait_s = max_wait_s
        self.in_use = 0
        self.peak = 0
        self._kept: "OrderedDict[Hashable, Any]" = OrderedDict()
        self._seq = 0
        self._queue: list[tuple[int, int, int, asyncio.Future]] = []  # (rank, seq, cost, admitted)
        self._pumping = False
        self._collected = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: int | None = None

    @property
    def largest(self) -> int:
        """The most one piece of work may take. The part kept ``aside`` is for what goes on beside it:
        with all of it, work would wait until the last answer was taken by its client, and hold up
        what is behind it."""
        return self.total - int(self.total * self.aside)

    @property
    def waiting(self) -> int:
        return sum(1 for *_, f in self._queue if not f.done())

    # -- objects that are charged themselves ---------------------------------------------------

    def charge(self, obj: Any, bytes_: int) -> None:
        """Count ``bytes_`` until ``obj`` (weakly referenceable) is gone. Never waits: for what is
        in memory already."""
        self._take(bytes_)
        weakref.finalize(obj, self._gone, bytes_).atexit = False

    def _gone(self, bytes_: int) -> None:
        # Called where the last reference went, which may be a worker thread.
        if self._thread is not None and threading.get_ident() != self._thread:
            try:
                self._loop.call_soon_threadsafe(self._release, bytes_)
                return
            except RuntimeError:
                pass  # that loop is closed: nothing runs beside this
        self._release(bytes_)

    def keep(self, key: Hashable, obj: Any) -> None:
        """Keep ``obj``, which was charged, until room is needed."""
        self._kept[key] = obj
        self._kept.move_to_end(key)
        self._fits(0)

    def kept(self, key: Hashable) -> Any | None:
        obj = self._kept.get(key)
        if obj is not None:
            self._kept.move_to_end(key)
        return obj

    def forget(self, wanted: Callable[[Hashable], bool]) -> None:
        for key in [k for k in self._kept if wanted(k)]:
            self._kept.pop(key, None)

    # -- reservations -----------------------------------------------------------------------------

    def _take(self, bytes_: int) -> None:
        self.in_use += bytes_
        self.peak = max(self.peak, self.in_use)

    def _release(self, bytes_: int) -> None:
        self.in_use -= bytes_
        self._pump()

    def _fits(self, cost: int) -> bool:
        while self.in_use + cost > self.total and self._kept:
            self._kept.popitem(last=False)
        return self.in_use + cost <= self.total

    def _pump(self) -> None:
        if self._pumping:  # room given up by _fits below comes back here
            return
        self._pumping = True
        try:
            # Strictly in order: letting a small one past a large one would keep the large one
            # waiting for as long as small ones arrive.
            while self._queue:
                _, _, cost, admitted = self._queue[0]
                if not admitted.done():
                    if not self._fits(cost):
                        return
                    self._take(cost)
                    admitted.set_result(None)
                heapq.heappop(self._queue)
        finally:
            self._pumping = False

    def _collect(self) -> None:
        """Something waits for room: let go of what only a cycle still holds (the traceback of a
        failed request does that). An idle process would not get to it by itself."""
        if time.monotonic() - self._collected > 5:
            self._collected = time.monotonic()
            gc.collect()

    async def _enter(self, cost: int, rank: int, what: str) -> None:
        if cost > self.largest:
            raise TooLarge(cost, self.largest, what)
        self._loop, self._thread = asyncio.get_running_loop(), threading.get_ident()
        if cost <= self.SMALL and self.in_use + cost <= self.total + self.total // 16:
            self._take(cost)  # a few rows of a tree that is there do not wait for the reading of another
            return
        # Counted per rank, so a queue full of background work does not refuse what a user waits for.
        ahead = sum(1 for r, _, _, f in self._queue if r == rank and not f.done())
        self._seq += 1
        admitted: asyncio.Future = self._loop.create_future()
        heapq.heappush(self._queue, (rank, self._seq, cost, admitted))
        self._pump()
        if admitted.done():
            return
        retry_after = min(30, 5 + ahead // 4)
        self._collect()
        try:
            if self.max_waiting is not None and ahead >= self.max_waiting:
                raise Overloaded("too many large documents are waiting to be read", retry_after)
            await asyncio.wait_for(asyncio.shield(admitted), self.max_wait_s)
        except BaseException as exc:
            if admitted.done() and not admitted.cancelled():
                self._release(cost)  # admitted in the same moment it gave up
            else:
                admitted.cancel()
                self._pump()
            if isinstance(exc, TimeoutError):
                raise Overloaded("the server is busy reading large documents", retry_after) from None
            raise

    @asynccontextmanager
    async def reserve(self, cost: int, *, urgent: bool = False, what: str = "this") -> AsyncIterator[Reservation]:
        """Hold ``cost`` bytes. Do not hold another reservation, or a large object, while waiting for
        this one."""
        await self._enter(cost, 0 if urgent else 1, what)
        held = Reservation(self, cost)
        try:
            yield held
        finally:
            self._release(held.cost)

    async def run(
        self, cost: int, use: Callable[[Reservation], Awaitable[Any]], *, urgent: bool = False, what: str = "this"
    ) -> Any:
        """``use`` with ``cost`` reserved; once more, with all one may take, if that was too little."""
        try:
            async with self.reserve(cost, urgent=urgent, what=what) as held:
                return await use(held)
        except Underestimated as exc:
            needed = exc.needed
        try:
            async with self.reserve(max(needed, self.largest), urgent=urgent, what=what) as held:
                return await use(held)
        except Underestimated as exc:
            raise TooLarge(exc.needed, self.largest, what) from None


#: The budget of the asset routes: hierarchies, patches, roll-ups, and the bodies made of them.
ASSET_BUDGET = MemoryBudget(
    int(os.environ.get("ADA_ASSET_MEMORY_BYTES", str(512 * 1024 * 1024))),
    aside=1 / 8,
    max_waiting=int(os.environ.get("ADA_ASSET_MEMORY_MAX_WAITING", "128")),
    max_wait_s=float(os.environ.get("ADA_ASSET_MEMORY_MAX_WAIT_S", "30")),
)


class Work:
    """One shared computation. It sets ``started`` once it holds what it waited for."""

    __slots__ = ("task", "waiters", "started")

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.waiters = 0
        self.started = False


class SharedWork:
    """Equal requests share one computation; see the module docstring for when it is dropped."""

    def __init__(self) -> None:
        self._work: dict[Hashable, Work] = {}

    def __len__(self) -> int:
        return len(self._work)

    async def run(self, key: Hashable, compute: Callable[[Work], Awaitable[Any]]) -> Any:
        work = self._work.get(key)
        if work is None or work.task.get_loop() is not asyncio.get_running_loop():
            work = Work()
            work.task = asyncio.ensure_future(compute(work))
            self._work[key] = work
            work.task.add_done_callback(lambda task, w=work: self._finished(key, w, task))
        work.waiters += 1
        try:
            # Shielded: one caller going away must not cancel what the others wait for.
            return await asyncio.shield(work.task)
        finally:
            work.waiters -= 1
            if work.waiters == 0 and not work.started and not work.task.done():
                work.task.cancel()
                self._forget(key, work)  # at once: the next asker must not join a cancelled one
            del work  # else the traceback of a caller that left keeps the result

    def _forget(self, key: Hashable, work: Work) -> None:
        if self._work.get(key) is work:
            del self._work[key]

    def _finished(self, key: Hashable, work: Work, task: asyncio.Task) -> None:
        self._forget(key, work)
        if not task.cancelled():
            task.exception()  # retrieved, for the case that every caller left


class ProcessGate:
    """At most ``limit`` at once in the process. One semaphore per event loop, since a semaphore
    belongs to the loop it was first waited on."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._by_loop: "weakref.WeakKeyDictionary[Any, asyncio.Semaphore]" = weakref.WeakKeyDictionary()

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._by_loop.get(loop)
        if sem is None:
            sem = self._by_loop[loop] = asyncio.Semaphore(self.limit)
        return sem

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._semaphore():
            yield


async def in_thread(fn: Callable, *args: Any) -> Any:
    """``fn`` in a worker thread. A thread cannot be stopped, so a cancelled caller waits for it:
    else its reservation would be given back while the thread still fills the memory."""
    running = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        await asyncio.wait({running})
        raise


async def read_decoded(storage, scope, key: str, check: Callable[[int], None]) -> bytes:
    """The object at ``key``, decompressed, telling ``check`` the decoded bytes so far before it goes
    on: a small object can hold a very large document."""
    out = bytearray()
    unzip = None
    async for chunk in storage.iter_raw(scope, key):
        if not out and unzip is None and chunk[:2] == b"\x1f\x8b":
            unzip = zlib.decompressobj(zlib.MAX_WBITS | 16)
        if unzip is None:
            check(len(out) + len(chunk))
            out += chunk
            continue
        while chunk:
            out += unzip.decompress(chunk, 1024 * 1024)
            check(len(out))
            chunk = unzip.unconsumed_tail
    while unzip is not None and not unzip.eof:
        more = unzip.decompress(b"", 1024 * 1024)
        if not more:
            break
        out += more
        check(len(out))
    return bytes(out)


async def _hung_up(request) -> None:
    """Returns when ``request``'s caller has gone. Not ``request.is_disconnected()``: it cancels its
    read at once, and behind an HTTP middleware, which wraps that read, it never sees the message."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def while_connected(request, answer: Awaitable[Any]) -> Any:
    """``answer``, cancelled when ``request``'s caller goes away before it is there. The server does
    not cancel a handler by itself then. For a request whose body nobody reads: what is left of it is
    skipped. ``request`` may be None (called without one)."""
    task = asyncio.ensure_future(answer)
    if request is None:
        return await task
    gone = asyncio.ensure_future(_hung_up(request))
    try:
        await asyncio.wait({task, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done() and gone.exception() is None:
            raise HTTPException(status_code=499, detail="the caller went away")
        return await task
    finally:
        for t in (task, gone):
            if not t.done():
                t.cancel()
        del task, gone, t  # else the traceback of what is raised keeps the answer
