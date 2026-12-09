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

from ..geom.facade import Kernel

_STMT = re.compile(r"#(\d+)\s*=\s*((?:'(?:[^']|'')*'|[^;'])*);", re.S)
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
    if k_scale == 1.0:
        wr = list(shapes)
    else:
        mat = np.diag([k_scale, k_scale, k_scale, 1.0])
        wr = [bk.transform(s, mat) for s in shapes]
    vols = list(volumes) if volumes is not None else [float(bk.volume(s)) if bk.solids(s) else 0.0 for s in shapes]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.stem + ".w.tmp.step")
    colors = [(0.7, 0.7, 0.7)] * len(wr)
    bk.write_step(wr, names_l, colors, str(tmp), unit=unit, schema=schema)
    raw = tmp.read_text(encoding="utf-8", errors="surrogateescape")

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
        if rt is not None and rt["products"] != names_l:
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
) -> dict[str, Any]:
    """Export ``{body_name: brep_text}`` as a named STEP file via ``kernel`` and return metadata."""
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
        )
        if not rec.get("ok") or not out.exists():
            return None, rec
        return out.read_bytes(), rec


__all__ = [
    "UNIT_M",
    "bodies_step_bytes",
    "export_bodies_step",
    "flatten_step",
    "name_products",
    "product_bases",
    "product_names",
    "step_header",
    "write_named_step",
]
