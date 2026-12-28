"""Named STEP export through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.

Writes AP214 STEP files in the declared unit (metres or millimetres) with one named product per
shape, optionally flattening the single-level OCAF assembly wrapper when every placement is the
identity, and verifies the round-trip back through ``CadBackend.read_step_shapes``.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from ada.cad.brep_text import without_placement
from ada.cad.step_members import (
    member_doc,
    step_string,
    with_members,
    with_solid_names,
    with_written_names,
)
from ada.config import logger
from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel

# A STEP string ``'it''s'`` is matched as the adjacent runs ``'it'`` ``'s'``: each text splits one
# way only, so a long run of quotes cannot make the statement pattern backtrack exponentially.
_STMT = re.compile(r"#(\d+)\s*=\s*((?:'[^']*'|[^;'])*);", re.S)
_STR = re.compile(r"'(?:[^']|'')*'")
_REF = re.compile(r"#(\d+)")
_PRODUCT = re.compile(r"#\d+\s*=\s*PRODUCT\s*\(\s*'((?:[^']|'')*)'")

UNIT_M: dict[str, float] = {"m": 1.0, "mm": 1e-3}


def product_names(text: str) -> list[str]:
    """All ``PRODUCT`` names appearing in a STEP text, in file order."""
    return [m.group(1).replace("''", "'") for m in _PRODUCT.finditer(text)]


def step_header(text: str) -> dict[str, Any]:
    """Schema string and declared length units from a STEP text."""
    sch = re.findall(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']*)'", text[:4000])
    un = re.findall(r"LENGTH_UNIT\(\)\s*NAMED_UNIT\(\*\)\s*SI_UNIT\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.\s*\)", text)
    units = sorted({"mm" if u == ".MILLI." else ("m" if u == "$" else u) for u in un})
    return {"schema": sch[0].strip() if sch else "", "length_units": units}


def _unique(names: Sequence[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return out


def product_bases(all_names: Sequence[str], mode: str = "short") -> dict[str, str]:
    """Map each body name to a short product name (text after the last ``_`` when unique across
    ``all_names``) or its full name when ``mode == "full"`` or when short names collide."""
    names = list(dict.fromkeys(all_names))
    short = {n: n.split("_")[-1] for n in names}
    count: dict[str, int] = {}
    for s in short.values():
        count[s] = count.get(s, 0) + 1
    return {n: (short[n] if mode == "short" and count[short[n]] == 1 and short[n] else n) for n in names}


def name_products(
    body_names: Sequence[str],
    mode: str = "short",
    bases: Mapping[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(unique_product_names, names_kept_full)`` for a sequence of body names."""
    own = product_bases(body_names, mode)
    base = {n: (bases or {}).get(n) or own[n] for n in own}
    if len(set(base.values())) != len(base):
        base = {n: n for n in own}
    kept_full = sorted(n for n in base if base[n] == n and n.split("_")[-1] != n)
    return _unique([base[n] for n in body_names]), kept_full


def flatten_step(text: str) -> tuple[str, str | None]:
    """Remove a trivial single-level OCAF assembly wrapper when every placement is the identity and
    every leaf body has one geometry product. Returns ``(text, reason_kept_or_None)``."""
    head_end = text.find("DATA;")
    if head_end < 0:
        return text, "no DATA section"
    stmts = {int(m.group(1)): (m.group(2), m.span()) for m in _STMT.finditer(text, head_end)}
    bare = {i: _STR.sub("''", s[0]) for i, s in stmts.items()}
    refs = {i: [int(r) for r in _REF.findall(b)] for i, b in bare.items()}
    kind = {i: (m.group(1) if (m := re.match(r"\s*([A-Z0-9_]+)\s*\(", b)) else "(complex)") for i, b in bare.items()}
    nauo = sorted(i for i, k in kind.items() if k == "NEXT_ASSEMBLY_USAGE_OCCURRENCE")
    if not nauo:
        return text, None
    try:
        for i, k in kind.items():
            if k == "ITEM_DEFINED_TRANSFORMATION":
                a, b = [
                    [
                        [
                            float(x)
                            for x in re.findall(r"[-+]?\d+\.?\d*(?:[eE][-+]?\d+)?", bare[q][bare[q].index("(") :])
                        ]
                        for q in refs[ax]
                    ]
                    for ax in refs[i][:2]
                ]
                if len(a) != len(b) or any(abs(x - y) > 1e-12 for u, v in zip(a, b) for x, y in zip(u, v)):
                    return text, "a placement is not the identity"
        kids: dict[int, list[int]] = {}
        parents: dict[int, list[int]] = {}
        for i in nauo:
            a, b = refs[i][:2]
            kids.setdefault(a, []).append(b)
            parents.setdefault(b, []).append(a)
        if any(a in parents for a in kids):
            return text, "nested assemblies"

        def product_of(pd: int) -> int:
            return refs[refs[pd][0]][0]

        gone = {product_of(a) for a in kids}
        rename: dict[int, int] = {}
        for leaf, pp in parents.items():
            own = [a for a in pp if len(kids[a]) == 1]
            if len(own) > 1 or len(pp) - len(own) > 1:
                return text, "a product is used twice"
            if own and len(pp) > 1:
                rename[product_of(leaf)] = product_of(own[0])
            elif own:
                gone.discard(product_of(own[0]))
                return text, "one body under its assembly"
        if any(kind.get(i) != "PRODUCT" for i in list(gone) + list(rename)):
            return text, "product statements not found"
    except (KeyError, IndexError, ValueError) as exc:
        return text, f"assembly structure not understood ({type(exc).__name__})"

    referenced0 = {r for rr in refs.values() for r in rr}
    drop = set(gone)
    grew = True
    while grew:
        more = {i for i, rr in refs.items() if i not in drop and drop.intersection(rr)}
        drop |= more
        grew = bool(more)
    if any(kind[i] in ("MANIFOLD_SOLID_BREP", "ADVANCED_BREP_SHAPE_REPRESENTATION") for i in drop) or any(
        i in drop for i in rename
    ):
        return text, "the assembly's statements reach a body"
    n_products = sum(1 for i in drop if kind[i] == "PRODUCT")
    grew = True
    while grew:
        referenced = {r for i, rr in refs.items() if i not in drop for r in rr}
        more = {i for i in stmts if i not in drop and i in referenced0 and i not in referenced}
        drop |= more
        grew = bool(more)
    if sum(1 for i in drop if kind[i] == "PRODUCT") != n_products or any(
        kind[i] == "MANIFOLD_SOLID_BREP" for i in drop
    ):
        return text, "the clean-up reaches a body"

    two = re.compile(r"(\s*PRODUCT\s*\()\s*'(?:[^']|'')*'\s*,\s*'(?:[^']|'')*'", re.S)
    edits: list[tuple[int, int, str]] = []
    for i in drop:
        start, end = stmts[i][1]
        while end < len(text) and text[end] in "\r\n":
            end += 1
        edits.append((start, end, ""))
    for leaf, top in rename.items():
        nm = _STR.match(stmts[top][0][stmts[top][0].index("(") + 1 :].lstrip())
        m = two.match(stmts[leaf][0])
        if not nm or not m:
            return text, "product name not found"
        start, end = stmts[leaf][1]
        edits.append(
            (start, end, f"#{leaf} = {m.group(1).strip()}{nm.group(0)},{nm.group(0)}{stmts[leaf][0][m.end() :]};")
        )
    parts: list[str] = []
    at = 0
    for start, end, rep in sorted(edits):
        parts.extend((text[at:start], rep))
        at = end
    parts.append(text[at:])
    return "".join(parts), None


def _in_place(bk: Any, shape: Any) -> Any:
    """``shape`` with its placement put into its geometry; the same shape when it has none.

    The kernel writes a placed shape as an assembly with the placement on the part, whose product gets a generic
    name. A copying transform puts the matrix it is given into the geometry, and leaves a placement the shape has."""
    text, placement = without_placement(bk.serialize(shape))
    return shape if placement is None else bk.transform(bk.deserialize_brep(text), placement, copy=True)


def write_named_step(
    kernel: Kernel,
    shapes: Sequence,
    names: Sequence[str],
    out: str | Path,
    *,
    unit: str = "m",
    volumes: Sequence[float] | None = None,
    rel: float = 1e-3,
    schema: str = "AP214",
    verify: bool = True,
) -> dict[str, Any]:
    """Write ``shapes`` (in metres) to ``out`` as a named STEP file in ``unit`` (``"m"`` or
    ``"mm"``), attempt assembly flattening, and verify the read-back through ``kernel.backend``."""
    out_path = Path(out)
    if unit not in UNIT_M:
        raise ValueError(f"unsupported STEP unit {unit!r} (expected one of {sorted(UNIT_M)})")
    names_l = list(names)
    if len(set(names_l)) != len(names_l):
        raise ValueError("product names must be unique")
    bk = kernel.backend
    k_scale = 1.0 / UNIT_M[unit]
    wr = [_in_place(bk, s) for s in shapes]
    if k_scale != 1.0:
        mat = np.diag([k_scale, k_scale, k_scale, 1.0])
        wr = [bk.transform(s, mat) for s in wr]
    vols = list(volumes) if volumes is not None else [float(bk.volume(s)) if bk.solids(s) else 0.0 for s in shapes]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.stem + ".w.tmp.step")
    colors = [(0.7, 0.7, 0.7)] * len(wr)
    bk.write_step(wr, names_l, colors, str(tmp), unit=unit, schema=schema)
    raw = with_written_names(tmp.read_text(encoding="utf-8", errors="surrogateescape"), names_l)
    # the names as product_names gives them: those that are not ASCII in their coded form
    products = [n if n.isascii() else step_string(n)[1:-1].replace("''", "'") for n in names_l]

    def _check(text: str) -> tuple[dict[str, Any] | None, str | None]:
        hd = step_header(text)
        if schema.upper() == "AP214" and "AUTOMOTIVE_DESIGN" not in hd["schema"]:
            return None, f"schema {hd['schema']!r}"
        if hd["length_units"] and hd["length_units"] != [unit]:
            return None, f"length units {hd['length_units']}"
        if not verify:
            return {"bodies": len(wr), "products": product_names(text)}, None
        try:
            read_items = [
                d for d in bk.read_step_shapes(text.encode("utf-8", errors="surrogateescape"), "M") if bk.faces(d.shape)
            ]
        except Exception as exc:  # noqa: BLE001
            return None, f"read_step_shapes failed: {exc}"
        # Keep only items whose name matches an expected product (filters assembly wrappers/sub-faces)
        by_name = {n: [] for n in names_l}
        for d in read_items:
            if d.name in by_name:
                by_name[d.name].append(d)
        back = [by_name[n][0] for n in names_l if by_name[n]]
        if len(back) != len(names_l):
            if len(read_items) == len(names_l):
                back = read_items
            else:
                return None, f"read back {len(back)} matched bodies (expected {len(names_l)})"
        worst = 0.0
        moved: list[dict[str, Any]] = []
        vback: list[float] = []
        tv = sum(vols)
        for d, v in zip(back, vols):
            sols = bk.solids(d.shape)
            vb = sum(float(bk.volume(s)) for s in sols) if sols else 0.0
            vback.append(vb)
            err = abs(vb - v) / abs(v) if v else abs(vb)
            if err > 1e-6:
                moved.append(
                    {
                        "product": d.name,
                        "volume": v,
                        "volume_rel": (vb - v) / v if v else vb,
                        "read_back_type": bk.shape_type(d.shape),
                        "valid_read_back": bool(bk.is_valid(d.shape)),
                    }
                )
            worst = max(worst, err)
            if err > rel and abs(vb - v) > 1e-6 * tv:
                return None, f"volume of {d.name} changed in round-trip ({err:.2e} relative)"
        tb = sum(vback)
        return (
            {
                "bodies": len(back),
                "worst_volume_rel": worst,
                "total_volume": tv,
                "total_volume_read_back": tb,
                "total_volume_rel": abs(tb - tv) / tv if tv else 0.0,
                "volume_moved_over_1e-6": moved,
                "products": product_names(text),
            },
            None,
        )

    rec: dict[str, Any] = {"writer": kernel.name, "schema": schema, "unit": unit}
    flat, why = flatten_step(raw)
    rt = None
    if why is None:
        rt, why = _check(flat)
        if rt is not None and rt["products"] != products:
            rt, why = None, f"{len(rt['products'])} PRODUCT statements for {len(names_l)} bodies"
    if rt is None:
        rec.update(assembly_flattened=False, assembly_kept_why=why)
        flat = raw
        rt, why2 = _check(raw)
        if rt is None:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"{why2}; assembly not flattened: {why}")
    else:
        rec["assembly_flattened"] = True

    tmp.write_text(flat, encoding="utf-8", errors="surrogateescape")
    tmp.replace(out_path)
    rec.update(
        products=len(rt["products"]),
        roundtrip={k: v for k, v in rt.items() if k != "products"},
    )
    return rec


def _add_members(kernel: Kernel, path: Path, members: Mapping, bnames, pnames, shapes, vols, full: bool) -> int:
    """Write the member data beside the bodies of the file ``path``; the file changes only when all of it is there."""
    docs, seen = {}, dict.fromkeys(bnames, 0)
    for bn, pn, shape, vol in zip(bnames, pnames, shapes, vols):
        seen[bn] += 1
        docs[pn] = member_doc(
            bn,
            members.get(bn),
            piece=seen[bn],
            pieces=bnames.count(bn),
            full=full,
            size=(vol, kernel.backend.center_of_mass(shape)),
        )
    text = with_solid_names(path.read_text(encoding="utf-8", errors="surrogateescape"))
    path.write_bytes(with_members(text, docs).encode("utf-8", errors="surrogateescape"))
    return len(docs)


def export_bodies_step(
    kernel: Kernel,
    bodies: Mapping[str, str],
    out_path: str | Path,
    *,
    unit: str = "m",
    names_mode: str = "short",
    bases: Mapping[str, str] | None = None,
    solids_only: bool = False,
    schema: str = "AP214",
    members: Mapping[str, Any] | None = None,
    full_members: bool = True,
) -> dict[str, Any]:
    """Export ``{body_name: brep_text}`` as a named STEP file via ``kernel`` and return metadata.

    ``members``: ``{body name: PlateSpec | SolidSpec}``, written beside each body as its member data
    (:mod:`ada.cad.step_members`). When that fails the file stays without it, with a warning and the reason as
    ``members_error`` in the record. ``full_members=False`` writes what the member is but not its description, for
    bodies that were changed since they were built from it."""
    bk = kernel.backend
    shapes: list = []
    bnames: list[str] = []
    failed: list[dict[str, str]] = []
    for name, brep in bodies.items():
        if not brep:
            failed.append({"name": name, "why": "empty B-rep"})
            continue
        try:
            sh = bk.deserialize_brep(brep)
            sols = bk.solids(sh)
            parts = sols if sols else ([] if solids_only else ([sh] if bk.faces(sh) else []))
            if not parts:
                failed.append({"name": name, "why": "no solid in the B-rep"})
            for p in parts:
                shapes.append(p)
                bnames.append(name)
        except Exception as exc:  # noqa: BLE001
            failed.append({"name": name, "why": f"B-rep not readable: {str(exc)[:80]}"})
    if not shapes:
        return {"ok": False, "why": "no body to write", "failed": failed}
    pnames, kept_full = name_products(bnames, names_mode, bases)
    vols = [float(bk.volume(s)) if bk.solids(s) else 0.0 for s in shapes]
    rec = write_named_step(kernel, shapes, pnames, out_path, unit=unit, volumes=vols, schema=schema)
    if members is not None:
        try:
            rec["members"] = _add_members(kernel, Path(out_path), members, bnames, pnames, shapes, vols, full_members)
        except Exception as exc:  # noqa: BLE001 - an extra: the bodies are written and checked already
            rec.update(members=0, members_error=f"{type(exc).__name__}: {exc}"[:200])
            logger.warning("%s: written without its member data (%s)", Path(out_path).name, rec["members_error"])
    mp = kernel.mass_props(shapes)
    rec.update(
        ok=True,
        names=names_mode,
        names_kept_full=kept_full,
        failed=failed,
        solids=[
            {
                "index": i,
                "name": bn,
                "product": pn,
                "type": bk.shape_type(s),
                "volume": float(v),
                "centroid": [float(x) for x in mp.centroids[i]],
            }
            for i, (s, bn, pn, v) in enumerate(zip(shapes, bnames, pnames, vols))
        ],
    )
    return rec


def bodies_step_bytes(
    kernel: Kernel,
    bodies: Mapping[str, str],
    *,
    unit: str = "m",
    names_mode: str = "short",
    bases: Mapping[str, str] | None = None,
    solids_only: bool = False,
    schema: str = "AP214",
    members: Mapping[str, Any] | None = None,
    full_members: bool = True,
) -> tuple[bytes | None, dict[str, Any]]:
    """In-memory helper: export ``bodies`` to a temporary STEP file and return ``(bytes, record)``."""
    with tempfile.TemporaryDirectory(prefix="hexpipe_step_") as tmpdir:
        out = Path(tmpdir) / "bodies.step"
        rec = export_bodies_step(
            kernel,
            bodies,
            out,
            unit=unit,
            names_mode=names_mode,
            bases=bases,
            solids_only=solids_only,
            schema=schema,
            members=members,
            full_members=full_members,
        )
        if not rec.get("ok") or not out.exists():
            return None, rec
        return out.read_bytes(), rec


def export_fused_manifold_step(
    kernel: Kernel,
    bodies: Mapping[str, str],
    out_path: str | Path,
    *,
    tolerance: float = 1e-5,
    unit: str = "m",
    schema: str = "AP214",
    name: str = "assembly",
) -> dict[str, Any]:
    """Fuse active adjusted bodies into a valid closed manifold solid (one solid per connected
    component, internal shared faces removed) and export as AP214 STEP with round-trip verification.

    Uses ``non_manifold_merge`` + ``free_faces`` + ``make_volumes_from_faces`` (falling back to
    sequential ``UNION``) followed by ``unify_coplanar_faces``.
    """
    bk = kernel.backend
    solids: list = []
    vol_in = 0.0
    for _bname, brep in sorted(bodies.items()):
        if not brep:
            continue
        sh = bk.deserialize_brep(brep)
        for s in bk.solids(sh) or ([sh] if bk.shape_type(sh) == "solid" else []):
            solids.append(s)
            vol_in += float(bk.volume(s))
    if not solids:
        return {"ok": False, "why": "no input solids"}

    def _tighten(sh):
        fn = getattr(bk, "tighten_tolerance", None)
        if fn is None:
            return sh
        try:
            t_sh, _ = fn(sh, 1e-7)
            if bk.is_valid(t_sh) and bk.shell_closed(t_sh):
                return t_sh
        except Exception:  # noqa: BLE001
            pass
        return sh

    def _seq_union(src_solids: list) -> list:
        acc = src_solids[0]
        for s in src_solids[1:]:
            acc = bk.boolean(BoolOpEnum.UNION, acc, s)
        try:
            u = kernel.unified_faces(acc)
            if bk.is_valid(u) or not bk.is_valid(acc):
                acc = u
        except Exception:  # noqa: BLE001
            pass
        out_s = bk.solids(acc) or [acc]
        return [_tighten(s) for s in out_s]

    def _keep_material(cand_solids: list, ref_solids: list) -> list:
        """Filter ``make_volumes_from_faces`` regions to keep material solids and drop enclosed air cavities."""
        if not cand_solids:
            return []
        ref_bbs = [np.asarray(bk.bbox(r), float) for r in ref_solids]
        kept = []
        for s in cand_solids:
            try:
                v = float(bk.volume(s))
                if v <= 1e-12:
                    continue
                pt = np.asarray(kernel.inside_point(s), float).reshape(1, 3)
            except Exception:  # noqa: BLE001
                continue
            p0 = pt[0]
            inside_any = False
            for r, bb in zip(ref_solids, ref_bbs):
                if np.any(p0 < bb[:3] - 1e-6) or np.any(p0 > bb[3:] + 1e-6):
                    continue
                try:
                    if bool(kernel.inside(r, pt)[0]):
                        inside_any = True
                        break
                except Exception:  # noqa: BLE001
                    continue
            if inside_any:
                kept.append(s)
        return kept

    def _nonmanifold_edge_count(sh) -> int:
        """Count non-degenerate edges incident to > 2 faces on ``sh`` (zero for a strictly 2-manifold solid)."""
        counts: dict[tuple, int] = {}
        for f in bk.faces(sh):
            seen_f: set[tuple] = set()
            for e, ei in zip(bk.edges(f), bk.edge_infos(f)):
                if ei.length < 1e-8:
                    continue
                ek = (bk.face_id(e), tuple(np.round(np.asarray(ei.mid, float), 6)), round(float(ei.length), 6))
                if ek not in seen_f:
                    seen_f.add(ek)
                    counts[ek] = counts.get(ek, 0) + 1
        return sum(1 for c in counts.values() if c > 2)

    def _outer_skin_build(src_solids: list, tol_nm: float, *, strict: bool = True) -> list:
        merged = bk.non_manifold_merge(src_solids, tolerance=tol_nm, glue=False)
        m_solids = bk.solids(merged)
        outer = bk.free_faces(m_solids)
        built = bk.make_volumes_from_faces(outer, tolerance=tol_nm)
        mat = _keep_material(built, src_solids)
        if not mat:
            return []
        cand: list = []
        for s in mat:
            s_t = _tighten(s)
            t0 = float(bk.max_tolerance(s_t))
            try:
                u = kernel.unified_faces(s_t)
                us = bk.solids(u)
                if (
                    us
                    and all(bk.is_valid(x) and bk.shell_closed(x) for x in us)
                    and max(float(bk.max_tolerance(x)) for x in us) <= max(5e-6, 2.0 * t0)
                    and all(_nonmanifold_edge_count(x) == 0 for x in us)
                ):
                    cand.extend(_tighten(x) for x in us)
                    continue
            except Exception:  # noqa: BLE001
                pass
            cand.append(s_t)
        vol_cand = sum(float(bk.volume(s)) for s in cand)
        if not (
            cand
            and all(bk.is_valid(s) and bk.shell_closed(s) for s in cand)
            and (vol_in <= 0.0 or 0.95 * vol_in <= vol_cand <= 1.02 * vol_in)
        ):
            return []
        if strict:
            if max(float(bk.max_tolerance(s)) for s in cand) > max(5.5e-6, float(tolerance)):
                return []
            if any(_nonmanifold_edge_count(s) > 0 for s in cand):
                return []
        return cand

    solids = [_tighten(s) for s in solids]

    fused_solids: list = []
    method = "non_manifold_outer_skin"
    for tol_try in (min(float(tolerance), 1e-6), max(float(tolerance), 1e-5)):
        try:
            fused_solids = _outer_skin_build(solids, tol_try, strict=True)
            if fused_solids:
                break
        except Exception:  # noqa: BLE001
            fused_solids = []

    if not fused_solids:
        # Re-normalise input B-reps via in-memory STEP round-trip so stale boolean tolerances
        # do not leave degenerate zero-thickness shells during outer-skin construction.
        try:
            step_buf, _ = bodies_step_bytes(kernel, bodies, unit="mm", schema=schema)
            norm_items = bk.read_step_shapes(step_buf, "M")
            norm_solids = [s for d in norm_items for s in bk.solids(d.shape)]
            if len(norm_solids) == len(solids):
                for tol_try in (1e-6, 1e-5):
                    fused_solids = _outer_skin_build(norm_solids, tol_try, strict=True)
                    if fused_solids:
                        method = "non_manifold_outer_skin_normalized"
                        break
                if not fused_solids:
                    fused_solids = _outer_skin_build(norm_solids, 1e-6, strict=False)
                    if fused_solids:
                        method = "non_manifold_outer_skin_normalized"
        except Exception:  # noqa: BLE001
            fused_solids = []

    if not fused_solids:
        method = "sequential_union"
        fused_solids = _seq_union(solids)

    pnames = [name] if len(fused_solids) == 1 else [f"{name}_{i + 1}" for i in range(len(fused_solids))]
    step_rec = write_named_step(kernel, fused_solids, pnames, out_path, unit=unit, schema=schema)
    # Inspect the STEP round-trip solids (reflects the true exported MANIFOLD_SOLID_BREP without any
    # transient internal faces left over from volume reconstruction).
    check_solids = fused_solids
    try:
        rt_items = bk.read_step_shapes(Path(out_path).read_bytes(), "M")
        rt_sols = [s for d in rt_items for s in bk.solids(d.shape)]
        if len(rt_sols) == len(fused_solids):
            check_solids = rt_sols
    except Exception:  # noqa: BLE001
        pass
    valid_all = all(bk.is_valid(s) for s in check_solids)
    closed_all = all(bk.shell_closed(s) for s in check_solids)
    nm_edges = sum(_nonmanifold_edge_count(s) for s in check_solids)
    vol_out = sum(float(bk.volume(s)) for s in check_solids)
    return {
        "ok": bool(valid_all and closed_all and nm_edges == 0),
        "method": method,
        "components": len(check_solids),
        "valid": valid_all,
        "closed": closed_all,
        "nonmanifold_edges": nm_edges,
        "volume_in": vol_in,
        "volume_out": vol_out,
        "volume_rel": abs(vol_out - vol_in) / vol_in if vol_in else 0.0,
        "max_tolerance": max((float(bk.max_tolerance(s)) for s in check_solids), default=0.0),
        "faces": sum(len(bk.faces(s)) for s in check_solids),
        "step": step_rec,
    }


def export_nonmanifold_partition(
    kernel: Kernel,
    cell_breps: Mapping[str, str],
    *,
    brep_path: str | Path | None = None,
    step_path: str | Path | None = None,
    sat_path: str | Path | None = None,
    tolerance: float = 1e-5,
    unit: str = "m",
    schema: str = "AP214",
) -> dict[str, Any]:
    """Glue all partitioned cells into a valid non-manifold composite geometry (shared internal
    faces via ``non_manifold_merge(..., glue=True)``) and export as lossless OCCT ``.brep``,
    AP214 STEP, and/or ACIS Cellular Topology ``.sat``."""
    bk = kernel.backend
    cells: list = []
    vol_in = 0.0
    for body in sorted(cell_breps):
        for sh in kernel.cells_from_brep(cell_breps[body]):
            cells.append(sh)
            vol_in += float(bk.volume(sh))
    if not cells:
        return {"ok": False, "why": "no partition cells"}

    def _eval_merge(m_sh, is_glued: bool):
        ms = bk.solids(m_sh)
        c_ = bk.check_shape(m_sh)
        n_val = sum(1 for s in ms if bk.is_valid(s))
        n_cls = sum(1 for s in ms if bk.shell_closed(s))
        return (
            bool(c_.valid and n_val == len(ms) and n_cls == len(ms) and len(ms) >= len(cells)),
            n_val + n_cls,
            m_sh,
            ms,
            c_,
            is_glued,
        )

    best = None
    for is_glued, tol_m in ((True, 0.0), (True, float(tolerance)), (False, min(float(tolerance), 1e-6))):
        try:
            cand = _eval_merge(bk.non_manifold_merge(cells, tolerance=tol_m, glue=is_glued), is_glued)
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
            if best[0]:
                break
        except Exception:  # noqa: BLE001
            continue
    if best is None:
        return {"ok": False, "why": "non_manifold_merge failed"}
    _, _, merged, m_solids, chk, glued = best
    sol_valid = all(bk.is_valid(s) for s in m_solids)
    sol_closed = all(bk.shell_closed(s) for s in m_solids)
    vol_out = sum(float(bk.volume(s)) for s in m_solids)

    # Count shared internal faces vs boundary faces by kernel TShape identity + geometric locator
    face_use: dict[tuple, int] = {}
    for s in m_solids:
        for f, fi in zip(bk.faces(s), bk.face_infos(s)):
            key = (bk.face_id(f), tuple(np.round(fi.centroid, 7)), round(float(fi.area), 7))
            face_use[key] = face_use.get(key, 0) + 1
    shared_faces = sum(1 for c in face_use.values() if c == 2)
    boundary_faces = sum(1 for c in face_use.values() if c == 1)
    multi_faces = sum(1 for c in face_use.values() if c > 2)

    if brep_path is not None:
        bp = Path(brep_path)
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(bk.serialize(merged), encoding="utf-8")

    step_rec: dict[str, Any] | None = None
    if step_path is not None:
        sp = Path(step_path)
        sp.parent.mkdir(parents=True, exist_ok=True)
        bk.write_step([merged], ["partition_nonmanifold"], [(0.7, 0.7, 0.7)], str(sp), unit=unit, schema=schema)
        step_rec = {
            "writer": kernel.name,
            "unit": unit,
            "schema": schema,
            "header": step_header(sp.read_text(encoding="utf-8", errors="replace")),
        }

    sat_rec: dict[str, Any] | None = None
    if sat_path is not None:
        from ada.cadit.sat.write.cellular import export_cellular_sat

        sat_unit = "mm" if unit == "mm" else "m"
        sat_rec = export_cellular_sat(bk, merged, sat_path, unit=sat_unit)

    return {
        "ok": bool(chk.valid and sol_valid and sol_closed and len(m_solids) >= len(cells)),
        "glued": glued,
        "shape_type": bk.shape_type(merged),
        "cells_in": len(cells),
        "solids_out": len(m_solids),
        "valid": bool(chk.valid and sol_valid),
        "all_cells_closed": sol_closed,
        "shared_internal_faces": shared_faces,
        "boundary_faces": boundary_faces,
        "multi_faces": multi_faces,
        "volume_in": vol_in,
        "volume_out": vol_out,
        "volume_rel": abs(vol_out - vol_in) / vol_in if vol_in else 0.0,
        "max_tolerance": float(bk.max_tolerance(merged)),
        "brep": str(brep_path) if brep_path is not None else None,
        "step": step_rec,
        "sat": sat_rec,
    }


__all__ = [
    "UNIT_M",
    "bodies_step_bytes",
    "export_bodies_step",
    "export_fused_manifold_step",
    "export_nonmanifold_partition",
    "flatten_step",
    "name_products",
    "product_bases",
    "product_names",
    "step_header",
    "write_named_step",
]
