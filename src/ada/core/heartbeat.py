"""A heartbeat for long CPU-bound loops, heard by whoever is listening.

A browser (Pyodide) conversion runs synchronously in a Web Worker, and the page kills a worker
that has said nothing for a while (``pyodide/jobWatchdog.ts``). A loop that reads nothing --
resolving tens of thousands of beams, mapping a result case's tables -- would say nothing for
a minute on a large model. Such a loop calls :func:`tick` every so often; when a conversion is
listening (:func:`listening`, which ``ada.cadit.wasm_convert`` enters around a bake) the tick
becomes a throttled progress report, and otherwise it costs a context-variable lookup.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import Callable, Iterator

_LISTENER: contextvars.ContextVar[Callable[[str | None], None] | None] = contextvars.ContextVar(
    "ada_heartbeat", default=None
)


def tick(detail: str | None = None) -> None:
    """Tell the listening conversion, if any, that work goes on (``detail``: what)."""
    listener = _LISTENER.get()
    if listener is not None:
        try:
            listener(detail)
        except Exception:  # noqa: BLE001 - a heartbeat must never fail the work
            pass


@contextlib.contextmanager
def listening(listener: Callable[[str | None], None] | None) -> Iterator[None]:
    """Route :func:`tick` to ``listener`` (a throttled one: ticks come often) inside the block."""
    token = _LISTENER.set(listener)
    try:
        yield
    finally:
        _LISTENER.reset(token)
