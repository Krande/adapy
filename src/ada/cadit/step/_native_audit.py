"""Shared completeness check for the native (adacpp) STEP writers."""

from __future__ import annotations


def require_complete_native_output(stats: dict, label: str, source) -> None:
    """Raise ``RuntimeError`` when a native writer's audit ``stats`` show it left geometry behind.

    Incomplete means any dropped face / recorded drop reason, or fewer solids written than read. The
    callers catch the error and fall back to the complete (per-solid Python / OCC) path rather than
    hand out a silently partial file.
    """
    solids_in = stats.get("solids_in")
    solids_out = stats.get("solids_out", 0)
    faces_dropped = stats.get("faces_dropped", 0)
    reasons = stats.get("drop_reasons")
    short = solids_in is not None and solids_out < solids_in
    if faces_dropped or reasons or short:
        raise RuntimeError(
            f"native {label} incomplete for {source} (solids_in={solids_in}, solids_out={solids_out}, "
            f"faces_dropped={faces_dropped}, reasons={reasons})"
        )
