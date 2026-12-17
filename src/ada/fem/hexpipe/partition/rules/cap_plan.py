"""The planned cap cuts: a cell whose two flat caps both carry imprints is cut along the imprint
edges of one cap that :func:`~ada.fem.hexpipe.partition.cap_plan.plan_cell` picked, all in one split.

Each cut is the rectangle over one cap edge through the cell's height, so it is as long as the edge
and no longer. A plan is taken only when a trial split gives exactly the planned pieces; otherwise
the cell is left to the sweep loop.
"""

from __future__ import annotations

import time

import numpy as np

from ..cap_plan import MAX_GROUP, plan_cell
from ..features import CellGeom
from ..split import ALGORITHMS, cut_record, rect_section, split

CURVE_SAMPLES = 17  # points along a curved cap edge
FLAT = 1e-6  # the faces of a cap lie in one plane within this
OVER = 1e-3  # the cut rectangles pass the caps by this


def _frame(du):
    a = np.eye(3)[int(np.argmin(np.abs(du)))]
    u = np.cross(du, a)
    u /= np.linalg.norm(u)
    return u, np.cross(du, u)


def cap_maps(cg: CellGeom, pr, du):
    """The two caps of a cell as 2D maps across ``du`` (see :mod:`..cap_plan`): (bottom, top, flat),
    each cap a list of faces of edge polylines, ``flat`` the caps (``"b"``, ``"t"``) that are one
    plane across ``du``. None for a cell without two caps."""
    if not pr.bottom or not pr.top:
        return None
    flat = ""
    for name, ids in (("b", pr.bottom), ("t", pr.top)):
        n0, c0 = pr.planes[ids[0]]
        if abs(abs(float(np.asarray(n0, float) @ du)) - 1.0) > 1e-9:
            continue
        if all(abs(float(pr.planes[f][0] @ n0)) > 1 - 1e-9 and abs(pr.planes[f][1] - c0) < FLAT for f in ids):
            flat += name
    u, v = _frame(du)
    faces = cg.faces()
    out = []
    for ids in (pr.bottom, pr.top):
        cap = []
        for f in ids:
            es = []
            for e in faces[f]["edges"]:
                if e["kind"] == "line":
                    P = np.array([e["start"], e["end"]])
                else:
                    P = cg.edge_samples(e["face"], e["pos"], CURVE_SAMPLES)
                es.append(np.c_[P @ u, P @ v])
            cap.append(es)
        out.append(cap)
    return out[0], out[1], flat


def _tools(kernel, shape, cg: CellGeom, pr, plan, du):
    """The plan's cut rectangles on the cell and their parts inside it: (rects, faces), or the reason
    there are none."""
    ids = pr.bottom if plan.base == "b" else pr.top
    faces = cg.faces()
    edges = [faces[ids[f]]["edges"][j] for f, j in plan.cuts]
    if any(e["kind"] != "line" for e in edges):
        return "curved"
    h = cg.samples() @ du
    h0, h1 = float(h.min()), float(h.max())
    w = (h1 - h0 + 2 * OVER) * du
    rects, sec = [], []
    for e in edges:
        a = e["start"] + (h0 - OVER - float(e["start"] @ du)) * du
        b = e["end"] + (h0 - OVER - float(e["end"] @ du)) * du
        fs = rect_section(kernel, shape, a, b, w)
        if not fs:
            return "refused"
        rects.append((a, b, w))
        sec += fs
    return rects, sec


def cap_plan_cuts(kernel, state, body: str, d, st: dict, cfg=None) -> None:
    """Cut every cell of ``state`` whose caps conflict by its plan. A plan whose trial split leaves a
    piece with several faces on both caps that does not sweep is made again with every base face on
    its own. Stats: ``st["cap_plan"]`` (``cells`` planned, ``cuts`` = cells cut, ``pieces``, ``piece_ids``, ``edges``,
    ``single`` = plans made again; ``curved``/``mismatch``/``refused`` = plans not taken)."""
    from ...config import PartitionConfig

    cfg = cfg or PartitionConfig()
    m2o = int(cfg.many_to_one_cap)
    du = np.asarray(d, float)
    du = du / np.linalg.norm(du)
    cs = {"cells": 0, "cuts": 0, "pieces": 0, "edges": 0, "piece_ids": []}
    t0 = time.perf_counter()
    for cell in list(state.ids()):
        shape = state.shape(cell)
        cg = CellGeom(kernel, shape)
        pr = cg.prism(d, m2o)
        if pr.caps_match or pr.bad:
            continue
        try:
            maps = cap_maps(cg, pr, du)
        except NotImplementedError:  # (a curve the backend cannot sample)
            maps = None
        if maps is None or not maps[2]:
            continue
        got, why = None, None
        for group in (MAX_GROUP, 1):
            plan = plan_cell(maps[0], maps[1], m2o, maps[2], group)
            if plan is None:
                break
            tools = _tools(kernel, shape, cg, pr, plan, du)
            if isinstance(tools, str):
                why = tools
                break
            trial = state.split(cell, tools[1], True)
            if not trial.ok or len(trial.shapes) != len(plan.groups):
                why = "mismatch"
                break
            stuck = 0
            for s in trial.shapes:
                ps = CellGeom(kernel, s).prism(d, m2o)
                stuck += (not ps.caps_match) and min(len(ps.bottom), len(ps.top)) > 1
            if not stuck or group == 1:
                got = (plan, *tools)
                break
            cs["single"] = cs.get("single", 0) + 1
        if got is None and why is None:
            continue
        cs["cells"] += 1
        if got is None:
            cs[why] = cs.get(why, 0) + 1
            continue
        plan, rects, sec = got
        at_ = kernel.inside_point(shape)
        pieces, _ = split(state, cell, sec, st, together=True)
        if not pieces or len(pieces) < 2:
            cs["refused"] = cs.get("refused", 0) + 1
            continue
        for a, b, w in rects:
            cut_record(
                st,
                "plane3",
                body,
                a,
                np.cross(b - a, du),
                at_,
                True,
                ALGORITHMS["cap_plan"],
                pieces,
                points=[a, b, a + w],
                section_points=[0.5 * (a + b) + 0.5 * w],
                rect=[a, b, w],
            )
        cs["cuts"] += 1
        cs["pieces"] += len(pieces)
        cs["piece_ids"] += [int(p) for p in pieces]
        cs["edges"] += len(rects)
    cs["seconds"] = round(time.perf_counter() - t0, 2)
    st["cap_plan"] = cs
