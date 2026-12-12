"""The journal's cut operations on a body's cells.

* ``extend_face`` (:func:`extend_cuts`): every outline edge of the extended face, with the face's
  normal, spans a cut plane; it cuts the cell holding each ``into`` locator (and that cell's pieces
  from the planes before). Planes leaving a piece thinner than ``extend_min`` are skipped.
* ``partition_cells_by_plane`` (:func:`user_plane_cuts`): one whole-cell plane cut per listed cell
  (a locator inside it); the plane by ``point_normal``, ``three_points`` or ``normal_to_edge``.
"""

from __future__ import annotations

import numpy as np

from ..features import CellGeom
from ..split import ALGORITHMS, crossing, cut_record, find_cells, plane_section, split
from .sweep_loop import SIDE_EPS


def _one_cell(kernel, state, loc):
    hit = find_cells(kernel, state, loc)
    if len(hit) != 1:
        return None, "cell not found" if not hit else f"ambiguous ({len(hit)} cells)"
    return hit[0], None


def _refusal(st) -> str:
    return str(st.pop("last_refusal", "no section"))


def extend_cuts(kernel, state, body: str, planes: list, st: dict, d=None, cfg=None) -> None:
    """See the module docstring. ``planes``: [{face_normal, into: [locator], edges: [(a, b)],
    feature, side}]; ``d``: the body's sweep direction (reported per piece) or None.
    Stats: ``st["extend_face"]``."""
    from ...config import PartitionConfig

    pc = cfg or PartitionConfig()
    min_t = float(pc.extend_min)
    out = []
    for pl in planes or []:
        n = np.asarray(pl["face_normal"], float)
        for loc in pl.get("into") or []:
            r = {
                "feature": pl.get("feature"),
                "side": pl.get("side"),
                "into": [round(c, 5) for c in loc],
                "cuts": 0,
                "skipped": 0,
            }
            cell0, why = _one_cell(kernel, state, loc)
            if cell0 is None:
                out.append(dict(r, status=why))
                continue
            r["plate"] = body
            pieces = [cell0]
            for a_, b_ in pl.get("edges") or []:
                a_, b_ = np.asarray(a_, float), np.asarray(b_, float)
                m = np.cross(b_ - a_, n)
                if np.linalg.norm(m) < 1e-12:
                    continue
                m = m / np.linalg.norm(m)
                nxt = []
                for cell in pieces:
                    if cell not in state.ids():
                        continue
                    shape = state.shape(cell)
                    P = CellGeom(kernel, shape).samples()
                    if not len(P):
                        continue
                    crosses, thin = crossing(P, a_, m, SIDE_EPS)
                    if not crosses or thin < min_t:
                        r["skipped"] += 1
                        nxt.append(cell)
                        continue
                    sec = plane_section(kernel, shape, a_, m, a_, st, anchored=True)
                    at_ = kernel.inside_point(shape)
                    got, _ = split(state, cell, sec, st, 1e-2) if sec else (None, set())
                    got = got or []
                    if len(got) >= 2:
                        cut_record(
                            st,
                            "extend_face",
                            body,
                            a_,
                            m,
                            at_,
                            False,
                            ALGORITHMS["extend_face"],
                            got,
                            points=[a_, b_, a_ + n],
                            why=f"journal {pl.get('feature')}",
                        )
                        r["cuts"] += 1
                    else:
                        r.setdefault("refused", []).append(_refusal(st) if sec else "no section")
                    nxt += got if got else ([cell] if cell in state.ids() else [])
                pieces = nxt
            fin = []
            for c in pieces:
                if c not in state.ids():
                    continue
                ok = None
                if d is not None:
                    ok = bool(CellGeom(kernel, state.shape(c)).prism(d).caps_match)
                mp = kernel.mass_props([state.shape(c)])
                fin.append(
                    {
                        "at": np.round(mp.centroids[0], 4).tolist(),
                        "volume": round(float(mp.volumes[0]), 9),
                        "sweeps_along_plate": ok,
                    }
                )
            out.append(dict(r, status="done", pieces=fin))
    st["extend_face"] = out


def _plane_of(op):
    m = op.get("method") or "point_normal"
    if m == "three_points":
        P = np.asarray(op["points"], float).reshape(3, 3)
        p0, n = P[0], np.cross(P[1] - P[0], P[2] - P[0])
    elif m == "normal_to_edge":
        E = np.asarray(op["edge"], float).reshape(2, 3)
        n = E[1] - E[0]
        p0 = np.asarray(op["point"], float) if op.get("point") is not None else 0.5 * (E[0] + E[1])
    else:
        p0, n = np.asarray(op["point"], float), np.asarray(op["normal"], float)
    if np.linalg.norm(n) < 1e-12:
        raise ValueError("degenerate plane")
    return p0, n / np.linalg.norm(n)


def user_plane_cuts(kernel, state, body: str, ops: list, st: dict) -> None:
    """See the module docstring. Stats: ``st["user_plane_cuts"]``."""
    out = []
    for op in ops or []:
        r = {"feature": op.get("feature"), "method": op.get("method"), "cuts": 0, "cells": []}
        try:
            p0, n = _plane_of(op)
        except Exception as exc:  # noqa: BLE001 - a bad plane is reported, not raised
            out.append(dict(r, status=f"bad plane: {str(exc)[:60]}"))
            continue
        u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
        u /= np.linalg.norm(u)
        for loc in op.get("cells") or []:
            at = [round(float(c), 5) for c in loc]
            cell, why = _one_cell(kernel, state, loc)
            if cell is None:
                r["cells"].append({"at": at, "status": why})
                continue
            shape = state.shape(cell)
            if not crossing(CellGeom(kernel, shape).samples(), p0, n, SIDE_EPS)[0]:
                r["cells"].append({"at": at, "status": "the plane does not cross the cell"})
                continue
            sec = plane_section(kernel, shape, p0, n, None, st)
            at_ = kernel.inside_point(shape)
            got, _ = split(state, cell, sec, st, 0.0) if sec else (None, set())
            got = got or []
            if len(got) >= 2:
                cut_record(
                    st,
                    "user_plane",
                    body,
                    p0,
                    n,
                    at_,
                    False,
                    ALGORITHMS["user_plane"],
                    got,
                    points=[p0, p0 + u, p0 + np.cross(n, u)],
                    why=f"journal {op.get('feature')}",
                )
                r["cuts"] += 1
                r["cells"].append({"at": at, "status": "cut", "pieces": len(got)})
            else:
                r["cells"].append({"at": at, "status": "refused: " + (_refusal(st) if sec else "no section")})
        out.append(dict(r, status="done", unresolved=op.get("unresolved", 0)))
    st["user_plane_cuts"] = out
