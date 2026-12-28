"""What a conversion really ran on, told by the convert child to the worker that audits it.

The audit used to name the engine the worker PREDICTED from the requested pipeline. The fallbacks
happen in the child -- the native writer raises and the Python writer takes over, libtess2 yields
nothing and adacpp's OCC kernel does, the native IFC read covers too little and ifcopenshell reads
it -- and they were only logged there. So a GLB made by a fallback, or one with solids left out, was
audited as made by the requested engine, complete.

The child writes one marker line per event to stderr, the channel the worker already reads its
other per-conversion markers from (``worker.audit._attach_cpp_profiles``):

* ``fell_back(source, to, reason)`` -- an engine gave up and the next takes over;
* ``ran(engine, stats)`` -- the engine whose output is the result, with any solids it skipped;
* ``warn(text)`` -- something of the source the result lacks or states less exactly, in words for the
  user: the worker puts it on the job (``Job.warnings``), where the page that asked for it reads it.

:func:`parse` reads them back. Stdlib-only: both sides import it.
"""

from __future__ import annotations

import json
import sys
from typing import Any

MARKER = "[CONVERTENGINE-JSON] "


def _emit(event: dict) -> None:
    try:
        sys.stderr.write(MARKER + json.dumps(event, default=str) + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - provenance must never fail the conversion
        pass


def fell_back(source: str, to: str, reason: Any) -> None:
    """``source`` gave up (``reason``: the exception or a word); ``to`` takes over."""
    text = f"{type(reason).__name__}: {reason}" if isinstance(reason, BaseException) else str(reason)
    _emit({"event": "fallback", "from": source, "to": to, "reason": text[:500]})


def ran(engine: str, stats: dict | None = None) -> None:
    """``engine`` made the output. ``stats`` (a writer's own) gives the solids it skipped, if any."""
    event: dict = {"event": "ran", "engine": engine}
    if isinstance(stats, dict) and stats.get("skipped"):
        event["skipped"] = int(stats["skipped"])
        if stats.get("total") is not None:
            event["total"] = int(stats["total"])
        if stats.get("reasons"):
            event["reasons"] = stats["reasons"]
    _emit(event)


#: At most this many warnings are kept of one conversion, each cut to this length: they ride on the job record.
MAX_WARNINGS = 20
MAX_WARNING_CHARS = 500


def warn(text: str) -> None:
    """Tell the user who asked for the conversion ``text``."""
    _emit({"event": "warning", "text": str(text)[:MAX_WARNING_CHARS]})


def parse(log: bytes | str | None) -> dict | None:
    """``{"engine", "fallbacks": [...], "skipped"?, "total"?, "reasons"?, "warnings"?}`` from a child's output,
    or None when it says nothing. The last ``ran`` wins: an engine that ran and was then replaced
    did not make the result."""
    if not log:
        return None
    text = log.decode("utf-8", "replace") if isinstance(log, bytes) else log
    fallbacks: list[dict] = []
    last_ran: dict | None = None
    warnings: list[str] = []
    for line in text.splitlines():
        i = line.find(MARKER)
        if i < 0:
            continue
        try:
            event = json.loads(line[i + len(MARKER) :])
        except ValueError:
            continue  # a torn line must not fail the audit
        if not isinstance(event, dict):
            continue
        if event.get("event") == "fallback":
            fallbacks.append({k: event.get(k) for k in ("from", "to", "reason")})
        elif event.get("event") == "ran":
            last_ran = event
        elif event.get("event") == "warning" and event.get("text"):
            if (text_ := str(event["text"])) not in warnings and len(warnings) < MAX_WARNINGS:
                warnings.append(text_)
    if last_ran is None and not fallbacks and not warnings:
        return None
    out: dict = {"fallbacks": fallbacks}
    if last_ran is not None:
        out["engine"] = last_ran.get("engine")
        for key in ("skipped", "total", "reasons"):
            if key in last_ran:
                out[key] = last_ran[key]
    if warnings:
        out["warnings"] = warnings
    return out


def warnings_in(log: bytes | str | None) -> list[str]:
    """What a child's output has to tell the user (:func:`warn`)."""
    return (parse(log) or {}).get("warnings", [])


__all__ = ["MARKER", "fell_back", "parse", "ran", "warn", "warnings_in"]
