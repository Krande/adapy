"""Would a CAD system's swept mesher take the partition as it is? A report, no cut.

This mesher sweeps a cell with several faces on both caps, and it meshes a stack of cells as one: it
projects one cap mesh through all of them. A CAD system's swept mesher works a cell at a time, from the
cap of several faces (the source) to the cap of one face (the target), and the target takes the mesh the
sweep leaves on it. Three things then stop it, and :func:`cad_sweep_report` counts each:

``no_technique``
    a cell with several faces on both caps: no cap can be the target.
``double_driven``
    a face two sweeps push a mesh onto, one from each side. A *driver* is a cell with several faces on
    one cap: it pushes onto its one-face cap. A cell with one face on each cap passes on what is pushed
    onto it. Two drivers that face each other through such cells meet at a face (two plates with
    footprints on their outer sides and a plate between them, say). Cutting that face in two leaves two
    such faces; the footprints of one driver carried through to the other leave none.
``driven_side``
    a face a sweep pushes a cap mesh onto that is a side face of another cell (a side face takes a
    mapped mesh only).

The faces are the mesher's own (short edges collapsed): a CAD system may count more faces on a cap.
"""

from __future__ import annotations


def cad_sweep_report(tps: dict) -> dict:
    """``tps``: ``{cell: prism}``, a prism with ``bottom`` and ``top`` (lists of faces) and ``sides`` (an
    iterable of faces); a face two cells share has the same key in both. Returns ``{"cells": {"driver",
    "pass", "no_technique"} counts, "no_technique": [cell], "double_driven": [{"face", "cells",
    "drivers"}], "driven_side": [{"face", "cell", "side_of"}], "drivers": [cell]}`` (``drivers``: the
    cells behind the double-driven faces)."""
    kind: dict = {}
    for c, tp in tps.items():
        nb, nt = len(tp.bottom), len(tp.top)
        kind[c] = "no_technique" if (nb > 1 and nt > 1) else ("pass" if (nb == 1 and nt == 1) else "driver")
    side_of: dict = {}
    for c, tp in tps.items():
        for f in tp.sides:
            side_of.setdefault(f, []).append(c)

    pushed: dict = {}  # face -> {cell that pushes onto it: the driver the mesh comes from}
    for c, tp in tps.items():
        if kind[c] == "driver" and (len(tp.bottom) == 1 or len(tp.top) == 1):
            target = tp.bottom[0] if len(tp.bottom) == 1 else tp.top[0]
            pushed.setdefault(target, {})[c] = c
    changed = True
    while changed:
        changed = False
        for c, tp in tps.items():
            if kind[c] != "pass":
                continue
            b, t = tp.bottom[0], tp.top[0]
            for a, o in ((b, t), (t, b)):
                src = [r for k, r in pushed.get(a, {}).items() if k != c]
                if src and c not in pushed.get(o, {}):
                    pushed.setdefault(o, {})[c] = src[0]
                    changed = True

    double = [
        {"face": f, "cells": sorted(by), "drivers": sorted(set(by.values()))}
        for f, by in pushed.items()
        if len(by) >= 2
    ]
    driven_side = [
        {"face": f, "cell": c, "side_of": sorted(side_of[f])}
        for f, by in pushed.items()
        if f in side_of
        for c in sorted(by)
    ]
    counts = {k: 0 for k in ("driver", "pass", "no_technique")}
    for k in kind.values():
        counts[k] += 1
    return {
        "cells": counts,
        "no_technique": sorted(c for c, k in kind.items() if k == "no_technique"),
        "double_driven": sorted(double, key=lambda x: str(x["face"])),
        "driven_side": sorted(driven_side, key=lambda x: (str(x["face"]), str(x["cell"]))),
        "drivers": sorted({r for x in double for r in x["drivers"]}),
    }
