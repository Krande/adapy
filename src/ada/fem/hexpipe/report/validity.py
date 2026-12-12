"""STEP input validity checks (``input_validity@2``) behind :class:`~ada.fem.hexpipe.geom.facade.Kernel`.

Measures every solid in a published STEP file (header schema/unit/uncertainty, BRepCheck validity,
closed shell, stored tolerance, shortest/degenerate edges, faces used twice, zero-width faces,
duplicate edges, faceted-arc detection) and optionally applies safe tolerance tightening.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from ..geom.facade import Kernel
from ..input.refit import faceted as detect_faceted
from .step import write_named_step

VALIDITY_SCHEMA = "input_validity@2"
DEFAULT_STEP_FILES = ("input.step", "input_regularised.step", "input_all.step")


def step_file_header(path: str | Path) -> dict[str, Any]:
    """Parse schema, unit, extent, uncertainty, and solid/shell counts from a STEP file."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    sch = re.findall(r"FILE_SCHEMA\s*\(\s*\(([^;]*)\)\s*\)\s*;", text[:4000])
    unit = re.findall(
        r"LENGTH_UNIT\(\)\s*NAMED_UNIT\(\*\)\s*SI_UNIT\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.\s*\)",
        text,
    )
    unc = [float(x) for x in re.findall(r"UNCERTAINTY_MEASURE_WITH_UNIT\s*\(\s*LENGTH_MEASURE\(([^)]*)\)", text)]
    pts = np.array(
        [
            [float(v) for v in m.split(",")]
            for m in re.findall(r"CARTESIAN_POINT\('[^']*',\(([^)]*)\)\)", text)[:200000]
            if m.count(",") == 2
        ],
        dtype=float,
    )
    ext = float(np.linalg.norm(pts.max(0) - pts.min(0))) if len(pts) else 0.0
    u = "mm" if unit and unit[0] == ".MILLI." else ("m" if unit else None)
    return {
        "schema": sch[0].strip().strip("'") if sch else "",
        "unit": u,
        "extent_in_file_units": ext,
        "uncertainty": [min(unc), max(unc)] if unc else None,
        "solids_in_file": text.count("MANIFOLD_SOLID_BREP("),
        "shells_in_file": text.count("SHELL_BASED_SURFACE_MODEL("),
    }


def check_body_validity(
    kernel: Kernel,
    shape,
    *,
    stated_tol: float | None = None,
) -> dict[str, Any]:
    """Compute validity and CAD-import metrics for one shape through ``kernel``."""
    bk = kernel.backend
    sols = bk.solids(shape)
    chk = bk.check_shape(shape)
    mp = kernel.mass_props([shape])
    max_tol = float(bk.max_tolerance(shape))
    closed = bool(sols) and all(bk.shell_closed(s) for s in sols)
    vol = float(mp.volumes[0]) if sols else 0.0
    cen = [float(x) for x in mp.centroids[0]]

    faces = bk.faces(shape)
    finfos = bk.face_infos(shape)
    edges = bk.edges(shape)
    einfos = bk.edge_infos(shape)

    # Faces used twice on a solid
    fids = [bk.face_id(f) for f in faces]
    faces_used_twice = len(fids) - len(set(fids))

    # Edge lengths, degenerate edges, zero-width faces, duplicate edges
    edge_lens = [float(ei.length) for ei in einfos]
    pos_lens = [v for v in edge_lens if v > 0.0]
    shortest_edge = float(min(pos_lens)) if pos_lens else None
    degen_edges = len(edge_lens) - len(pos_lens)
    short_than_tol = sum(1 for v in pos_lens if v < max_tol)

    # Count edge-to-face adjacency using face_id / edge mid+length key
    edge_faces: dict[tuple, int] = {}
    zero_width = 0
    zero_width_at: list[list[float]] = []
    for f, fi in zip(faces, finfos):
        f_einfos = bk.edge_infos(f)
        peri = sum(float(ei.length) for ei in f_einfos)
        if peri > 0.0 and 2.0 * float(fi.area) / peri < 1e-6:
            zero_width += 1
            if len(zero_width_at) < 5:
                zero_width_at.append([round(float(v), 5) for v in fi.centroid])
        for ei in f_einfos:
            ek = (tuple(np.round(ei.mid, 6)), round(float(ei.length), 6))
            edge_faces[ek] = edge_faces.get(ek, 0) + 1
    free_edges = sum(1 for cnt in edge_faces.values() if cnt == 1)

    # Duplicate edges: two edges sharing endpoints and midpoint within tolerance
    dtol = max(1e-6, min(max_tol, 1e-4))
    dup_edges = 0
    dup_at: list[list[float]] = []
    for i, a in enumerate(einfos):
        if a.length <= 0:
            continue
        sa, ea, ma = np.asarray(a.start, float), np.asarray(a.end, float), np.asarray(a.mid, float)
        for b in einfos[i + 1 :]:
            if b.length <= 0 or abs(a.length - b.length) > max(dtol, 1e-6 * a.length):
                continue
            sb, eb, mb = np.asarray(b.start, float), np.asarray(b.end, float), np.asarray(b.mid, float)
            same_ends = (np.linalg.norm(sa - sb) < dtol and np.linalg.norm(ea - eb) < dtol) or (
                np.linalg.norm(sa - eb) < dtol and np.linalg.norm(ea - sb) < dtol
            )
            if same_ends and np.linalg.norm(ma - mb) < dtol:
                dup_edges += 1
                if len(dup_at) < 5:
                    dup_at.append([round(float(v), 5) for v in ma])

    # Faceted check via input.refit.faceted
    fm = detect_faceted(kernel, shape)

    m: dict[str, Any] = {
        "type": bk.shape_type(shape),
        "solids": len(sols),
        "valid": bool(chk.valid),
        "closed": closed,
        "max_tolerance": max_tol,
        "volume": vol,
        "centroid": cen,
        "faces": len(faces),
        "edges": len(edges),
        "faceted": bool(fm.get("faceted", False)),
        "facet_edges": int(fm.get("facet_edges", 0)),
        "facet_angle_deg": fm.get("facet_angle_deg"),
        "knuckle_lines": fm.get("knuckle_lines"),
        "facet_chain": fm.get("facet_chain"),
        "surfaces": fm.get("surfaces"),
        "faces_used_twice": faces_used_twice,
        "free_edges": free_edges,
        "shortest_edge": shortest_edge,
        "edges_shorter_than_tolerance": short_than_tol,
        "degenerate_edges": degen_edges,
        "duplicate_edges": dup_edges,
        "duplicate_edges_at": dup_at,
        "zero_width_faces": zero_width,
        "zero_width_at": zero_width_at,
    }

    why: list[str] = []
    if m["type"] != "solid" or m["solids"] != 1:
        why.append(f"not one solid ({m['type']}, {m['solids']} solids)")
    if not m["valid"]:
        why.append("BRepCheck invalid")
    if not m["closed"]:
        why.append(f"open shell ({free_edges} free edges)")
    if faces_used_twice:
        why.append(f"{faces_used_twice} faces used twice")
    if short_than_tol and shortest_edge is not None:
        why.append(
            f"{short_than_tol} edges shorter than tolerance (shortest {shortest_edge:.2e} m, tol {max_tol:.2e} m)"
        )
    if max_tol > 1e-5:
        why.append(f"loose tolerance {max_tol:.2e} m")
    if dup_edges:
        why.append(f"{dup_edges} duplicate edges")
    if zero_width:
        why.append(f"{zero_width} zero-width faces")
    if stated_tol and shortest_edge is not None and shortest_edge < stated_tol:
        why.append(f"shortest edge {shortest_edge:.2e} below file stated tolerance {stated_tol:.1e}")
    if m["faceted"]:
        why.append(
            f"faceted (chain {m.get('facet_chain')}, {m['facet_edges']} facet edges at ~{m['facet_angle_deg']} deg)"
        )
    m["why"] = "; ".join(why)
    return m


def repair_body(kernel: Kernel, shape) -> tuple[Any, list[dict[str, Any]]]:
    """Tighten stored tolerances when that preserves a single valid closed solid of the same
    volume (within 1e-6 relative) and reduces tolerance by at least 10%."""
    bk = kernel.backend
    recs: list[dict[str, Any]] = []
    try:
        t0 = float(bk.max_tolerance(shape))
        v0 = float(bk.volume(shape))
        if t0 <= 1.5e-7:
            return shape, recs
        s2, t1 = bk.tighten_tolerance(shape, 1e-7)
        sols = bk.solids(s2)
        v1 = float(bk.volume(s2)) if sols else 0.0
        good = (
            bk.is_valid(s2)
            and len(sols) == 1
            and bk.shell_closed(sols[0])
            and abs(v1 - v0) <= 1e-6 * abs(v0)
            and float(t1) < 0.9 * t0
        )
        rec: dict[str, Any] = {
            "what": "tolerance_tightened",
            "before": t0,
            "after": float(t1),
            "volume_rel": float((v1 - v0) / v0) if v0 else None,
        }
        if not good:
            rec["status"] = "refused"
            rec["why"] = "repaired copy did not keep a valid closed solid of the same volume with >=10% tighter tol"
        recs.append(rec)
        return (s2 if good else shape), recs
    except Exception as exc:  # noqa: BLE001
        recs.append({"what": "tolerance_tightened", "status": "refused", "why": str(exc)[:100]})
        return shape, recs


def validate_step_file(
    kernel: Kernel,
    path: str | Path,
    *,
    expected: Sequence[tuple[str, Sequence[float] | None, float | None]] = (),
    repair: bool = False,
    inplace: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read back a STEP file through ``kernel.backend.read_step_shapes``, measure every root solid,
    and optionally write a tolerance-repaired copy."""
    bk = kernel.backend
    fpath = Path(path)
    fname = fpath.name
    hd = step_file_header(fpath)
    frec: dict[str, Any] = {"header": hd, "written_through": kernel.name}
    notes: list[str] = []
    if not hd["schema"]:
        notes.append("the file declares no schema (empty FILE_SCHEMA)")

    scale = 1.0
    if hd["unit"] == "mm" and hd["extent_in_file_units"] < 200.0:
        notes.append(f"unit mismatch: file declares mm with extent {hd['extent_in_file_units']:.2f}")
        frec["unit_mismatch"] = True
    elif hd["unit"] == "mm":
        scale = 1e-3
    unc_m = (hd["uncertainty"][0] * scale) if hd["uncertainty"] else None

    roots = bk.read_step_shapes(fpath.read_bytes(), "MM" if hd["unit"] == "mm" else "M")
    items: list = []
    pnames: list[str] = []
    seen: list[np.ndarray] = []
    empty = 0
    dups = 0
    for r in roots:
        if not bk.faces(r.shape):
            empty += 1
            continue
        sub = [r.shape] if bk.shape_type(r.shape) != "compound" or not bk.solids(r.shape) else bk.solids(r.shape)
        for sh in sub:
            mp = kernel.mass_props([sh])
            key = np.r_[np.asarray(mp.centroids[0], float), float(mp.volumes[0]) if bk.solids(sh) else 0.0]
            if any(np.abs(key - k0).max() < 1e-9 for k0 in seen):
                dups += 1
                continue
            seen.append(key)
            items.append(sh)
            pnames.append(str(r.name or ""))
    frec.update(empty_roots=empty, duplicate_roots=dups)

    rows: list[dict[str, Any]] = []
    healed_sh: list = []
    used: set[int] = set()
    mat_scale = np.diag([scale, scale, scale, 1.0]) if scale != 1.0 else None

    for i, sh in enumerate(items):
        if mat_scale is not None:
            sh = bk.transform(sh, mat_scale)
        m = check_body_validity(kernel, sh, stated_tol=unc_m)
        name = None
        cand = [
            (float(np.linalg.norm(np.asarray(c, float) - m["centroid"])), idx)
            for idx, (_, c, _) in enumerate(expected)
            if c is not None and idx not in used
        ]
        if cand and min(cand)[0] < 5e-3:
            idx = min(cand)[1]
            used.add(idx)
            name = expected[idx][0]
            exp_vol = expected[idx][2]
            if exp_vol and m["volume"] and abs(m["volume"] - exp_vol) > 1e-4 * exp_vol:
                m["why"] = (m["why"] + "; " if m["why"] else "") + (
                    f"volume {m['volume']:.6e} differs from source {exp_vol:.6e}"
                )
                m["volume_source"] = exp_vol
        sh2, reps = repair_body(kernel, sh) if (repair and m["type"] == "solid") else (sh, [])
        healed_sh.append(sh2)
        row = {
            "name": name or pnames[i] or f"{fname}#{i}",
            "product": pnames[i] or None,
            "file": fname,
            "index": i,
            **{k: v for k, v in m.items() if k != "centroid"},
            "repairs": reps,
            "roundtrip": True,
        }
        rows.append(row)

    lost = [expected[k][0] for k in range(len(expected)) if k not in used and expected[k][1] is not None]
    out_file = fpath
    if repair and healed_sh:
        out_file = fpath if inplace else fpath.with_name(fpath.stem + ".healed.step")
        unique_names: list[str] = []
        seen_n: dict[str, int] = {}
        for i, n in enumerate(pnames):
            base = n or f"body_{i}"
            seen_n[base] = seen_n.get(base, 0) + 1
            unique_names.append(base if seen_n[base] == 1 else f"{base}_{seen_n[base]}")
        wrec = write_named_step(kernel, healed_sh, unique_names, out_file, unit=hd["unit"] or "m")
        frec["rewrite"] = wrec

    frec.update(
        healed_file=out_file.name,
        healed_header=step_file_header(out_file) if out_file.exists() else hd,
        roots=len(items),
        expected=len(expected),
        solids=sum(1 for r in rows if r["type"] == "solid"),
        not_solid=[r["name"] for r in rows if r["type"] != "solid"],
        invalid=[r["name"] for r in rows if not r["valid"]],
        open=[r["name"] for r in rows if not r["closed"]],
        faceted=[r["name"] for r in rows if r["faceted"]],
        roundtrip_failed=[r["name"] for r in rows if not r["roundtrip"]],
        faces_used_twice=[r["name"] for r in rows if r["faces_used_twice"]],
        short_edges=[r["name"] for r in rows if r["edges_shorter_than_tolerance"]],
        duplicate_edges=[r["name"] for r in rows if r.get("duplicate_edges")],
        zero_width_faces=[r["name"] for r in rows if r.get("zero_width_faces")],
        repaired=[r["name"] for r in rows if any(not x.get("status") for x in r["repairs"])],
        stated_tolerance_m=unc_m,
        missing_from_file=lost,
        notes=notes,
    )
    return frec, rows


def validate_run_steps(
    kernel: Kernel,
    run_dir: str | Path,
    *,
    files: Sequence[str] = DEFAULT_STEP_FILES,
    expected_by_file: Mapping[str, Sequence[tuple[str, Sequence[float] | None, float | None]]] | None = None,
    repair: bool = False,
    inplace: bool = False,
) -> dict[str, Any]:
    """Validate every present STEP file in ``run_dir`` and return an ``input_validity@2`` dict."""
    rdir = Path(run_dir)
    res: dict[str, Any] = {"schema": VALIDITY_SCHEMA, "unit": "m", "files": {}, "bodies": []}
    for fname in files:
        fpath = rdir / fname
        if not fpath.exists():
            continue
        t0 = time.perf_counter()
        try:
            exp = (expected_by_file or {}).get(fname, ())
            frec, rows = validate_step_file(kernel, fpath, expected=exp, repair=repair, inplace=inplace)
            frec["seconds"] = round(time.perf_counter() - t0, 2)
            res["files"][fname] = frec
            res["bodies"].extend(rows)
        except Exception as exc:  # noqa: BLE001
            res["files"][fname] = {"skipped": f"{type(exc).__name__}: {exc}"[:200]}
    return res


__all__ = [
    "DEFAULT_STEP_FILES",
    "VALIDITY_SCHEMA",
    "check_body_validity",
    "repair_body",
    "step_file_header",
    "validate_run_steps",
    "validate_step_file",
]
