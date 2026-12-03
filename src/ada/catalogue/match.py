"""Match references against a scope's catalogue.

A caller has a list of references a model uses -- beam sections (type and dimensions), plate
thicknesses and materials (grade and properties) -- and wants, for each one, the catalogue entries
that fit, best first, plus the rest of the catalogue to pick from when nothing does. The catalogue is
the scope's model-building catalogue (``GET /api/scopes/{scope}/catalogue/sections`` / ``materials``),
in the same row shape; ``POST /api/scopes/{scope}/catalogue/match`` reads it with the caller's
grants and runs :func:`match_references` on it.

A reference resolves by the first rule that applies:

1. ``catalogue`` -- it already names a catalogue entry (``catalogue_ref``) the catalogue has;
2. ``name``      -- an entry whose name, or the last ``/`` segment of its ref, is the reference's
   key (any case); for a material also an entry whose grade is;
3. ``match``     -- a section of the same type (spelling aliases folded) whose every dimension both
   sides name is within ``max(dim_tol_mm, dim_tol_rel * value)`` (at least ``min_dims`` compared),
   ranked by the largest relative miss; a plate of the same thickness (``plate_tol_mm``); a material
   whose ref, name or grade contains the key;

and a material entry whose E, yield strength or density contradicts the reference's by more than
``prop_tol_rel`` is never offered. The best candidate is ``chosen``; ``alternatives`` lists the other
entries of the same kind (same section type first), for a person to pick from.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

SECTION = "section"
PLATE = "plate"
MATERIAL = "material"

#: Section type spellings folded onto adapy's section types before comparing.
TYPE_ALIASES = {
    "TG": "T",
    "BG": "BOX",
    "RHS": "BOX",
    "SHS": "BOX",
    "IG": "I",
    "IPE": "I",
    "HEA": "I",
    "HEB": "I",
    "PIPE": "TUB",
}

_UNIT_TO_MM = {"m": 1000.0, "cm": 10.0, "in": 25.4, "mm": 1.0}


@dataclass(frozen=True)
class MatchOptions:
    """Tolerances and limits; the defaults are what the docstring above describes."""

    dim_tol_mm: float = 0.5
    dim_tol_rel: float = 0.005
    min_dims: int = 2
    plate_tol_mm: float = 0.01
    prop_tol_rel: float = 0.03
    max_alternatives: int = 200

    @classmethod
    def from_dict(cls, raw: dict | None) -> "MatchOptions":
        raw = raw or {}
        kwargs: dict[str, Any] = {}
        for name, kind in (
            ("dim_tol_mm", float),
            ("dim_tol_rel", float),
            ("min_dims", int),
            ("plate_tol_mm", float),
            ("prop_tol_rel", float),
            ("max_alternatives", int),
        ):
            if raw.get(name) is not None:
                value = kind(raw[name])
                if value < 0:
                    raise ValueError(f"{name} must not be negative")
                kwargs[name] = value
        return cls(**kwargs)


# --- helpers -------------------------------------------------------------------------------------


def canon_type(t: Any) -> str:
    s = str(t or "").strip().upper()
    return TYPE_ALIASES.get(s, s)


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _eq(a: Any, b: Any) -> bool:
    return bool(a) and str(a).strip().lower() == str(b or "").strip().lower()


def _contains(hay: Any, needle: str) -> bool:
    return bool(hay) and needle.lower() in str(hay).lower()


def same_name(ref: Any, name: Any, key: str) -> bool:
    """The entry's name, or the last ``/`` segment of its ref, is ``key`` (any case)."""
    if not key:
        return False
    if _eq(name, key):
        return True
    return _eq(str(ref or "").rstrip("/").rsplit("/", 1)[-1], key)


def section_row(row: dict) -> dict:
    """A catalogue section row as the matcher reads it: dimensions converted to mm."""
    section = row.get("section") if isinstance(row.get("section"), dict) else {}
    scale = _UNIT_TO_MM.get(str(section.get("units") or "mm").strip().lower(), 1.0)
    dims = {k: float(v) * scale for k, v in (section.get("dims") or {}).items() if _num(v) is not None}
    return {
        "ref": row.get("ref"),
        "name": row.get("name"),
        "use": row.get("use"),
        "type": section.get("type"),
        "dims_mm": dims,
        "gtype": row.get("gtype") or section.get("gtype"),
    }


def material_row(row: dict) -> dict:
    """A catalogue material row as the matcher reads it: its effective properties."""
    eff = ((row.get("material") or {}).get("effective")) or {}
    return {
        "ref": row.get("ref"),
        "name": row.get("name"),
        "grade": eff.get("grade"),
        "E": _num(eff.get("E")),
        "sig_y": _num(eff.get("sig_y")),
        "rho": _num(eff.get("rho")),
    }


def is_plate(s: dict) -> bool:
    return str(s.get("use") or "").lower() == "plate" or str(s.get("type") or "").upper() == "PLATE"


def dims_distance(need: dict[str, float], cand: dict[str, float], opts: MatchOptions) -> tuple[float | None, int]:
    """The largest relative miss over the dimensions both name, or ``None`` when one is out of
    tolerance; and how many were compared."""
    worst, compared = 0.0, 0
    for k, v in need.items():
        if k not in cand:
            continue
        compared += 1
        diff = abs(cand[k] - v)
        if diff > max(opts.dim_tol_mm, opts.dim_tol_rel * abs(v)):
            return None, compared
        worst = max(worst, diff / abs(v) if v else diff)
    return worst, compared


def _material_props(ref: dict) -> tuple[float | None, float | None, float | None]:
    """E, yield, density of a reference, under either spelling (``E`` / ``E_Pa`` ...)."""
    pick = lambda *keys: next((_num(ref.get(k)) for k in keys if _num(ref.get(k)) is not None), None)  # noqa: E731
    return pick("E", "E_Pa"), pick("sig_y", "sig_y_Pa"), pick("rho", "rho_kg_m3")


def _agree(a: float | None, b: float | None, tol: float) -> bool:
    return a is None or b is None or a == 0 or abs(a - b) <= tol * abs(a)


def _cand(row: dict, source: str | None, distance: float, note: str | None, gtype: str | None = None) -> dict:
    return {"ref": row["ref"], "name": row.get("name"), "gtype": row.get("gtype") or gtype, "source": source,
            "distance": distance, "note": note}  # fmt: skip


def _result(kind: str, ref: dict, describe: str, candidates: list[dict], alternatives: list[dict],
            needs_gtype: bool, gtype_fallback: str | None = None) -> dict:  # fmt: skip
    chosen = None
    if candidates:
        c = candidates[0]
        chosen = {
            "ref": c["ref"],
            "name": c.get("name"),
            "gtype": c.get("gtype") or gtype_fallback,
            "source": c["source"],
        }
    return {
        "kind": kind,
        "key": ref.get("key"),
        "describe": describe,
        "count": ref.get("count", 0),
        "example": ref.get("example"),
        "chosen": chosen,
        "resolved": bool(chosen) and (not needs_gtype or bool(chosen.get("gtype"))),
        "candidates": candidates,
        "alternatives": alternatives,
    }


# --- per kind ------------------------------------------------------------------------------------


def match_section(ref: dict, profiles: list[dict], opts: MatchOptions, *, require_gtype: bool = False) -> dict:
    key, typ = str(ref.get("key") or ""), ref.get("type")
    dims = {k: float(v) for k, v in (ref.get("dims_mm") or {}).items() if _num(v) is not None}
    describe = (f"{typ or ''} " + " ".join(f"{k}={_fmt(v)}" for k, v in dims.items())).strip()
    seen: set[str] = set()
    cands: list[dict] = []
    if ref.get("catalogue_ref"):
        for s in profiles:
            if s["ref"] == ref["catalogue_ref"] and s["ref"] not in seen:
                seen.add(s["ref"])
                cands.append(
                    _cand(s, "catalogue", 0.0, "the reference's own catalogue entry", ref.get("catalogue_gtype"))
                )
    for s in profiles:
        if s["ref"] not in seen and same_name(s["ref"], s.get("name"), key):
            seen.add(s["ref"])
            cands.append(_cand(s, "name", 0.0, "same name"))
    by_dims = []
    if typ:
        for s in profiles:
            if s["ref"] in seen or canon_type(s.get("type")) != canon_type(typ):
                continue
            d, n = dims_distance(dims, s["dims_mm"], opts)
            if d is None or n < opts.min_dims:
                continue
            by_dims.append(_cand(s, "match", d, f"{canon_type(typ)}, {n} dimensions within tolerance"))
    for c in sorted(by_dims, key=lambda c: (c["distance"], str(c["ref"]))):
        if c["ref"] not in seen:
            seen.add(c["ref"])
            cands.append(c)
    alts = [
        _cand(s, None, 0.0, None)
        for s in sorted(profiles, key=lambda s: (canon_type(s.get("type")) != canon_type(typ), str(s["ref"])))
        if s["ref"] not in seen
    ][: opts.max_alternatives]
    return _result(SECTION, ref, describe, cands, alts, require_gtype, ref.get("catalogue_gtype"))


def match_plate(ref: dict, plates: list[dict], opts: MatchOptions) -> dict:
    key, t = str(ref.get("key") or ""), _num(ref.get("thickness_mm"))
    describe = f"PLATE t={_fmt(t)}" if t is not None else "PLATE"
    seen: set[str] = set()
    cands: list[dict] = []
    if ref.get("catalogue_ref"):
        for s in plates:
            if s["ref"] == ref["catalogue_ref"] and s["ref"] not in seen:
                seen.add(s["ref"])
                cands.append(_cand(s, "catalogue", 0.0, "the reference's own catalogue entry"))
    for s in plates:
        if s["ref"] not in seen and same_name(s["ref"], s.get("name"), key):
            seen.add(s["ref"])
            cands.append(_cand(s, "name", 0.0, "same name"))
    if t is not None:
        for s in sorted(plates, key=lambda s: str(s["ref"])):
            st = s["dims_mm"].get("t")
            if s["ref"] not in seen and st is not None and abs(st - t) <= opts.plate_tol_mm:
                seen.add(s["ref"])
                cands.append(_cand(s, "match", 0.0, f"t={_fmt(t)}"))
    alts = [_cand(s, None, 0.0, None) for s in sorted(plates, key=lambda s: str(s["ref"])) if s["ref"] not in seen]
    return _result(PLATE, ref, describe, cands, alts[: opts.max_alternatives], False)


def match_material(ref: dict, materials: list[dict], opts: MatchOptions) -> dict:
    key = str(ref.get("key") or "").strip()
    e, fy, rho = _material_props(ref)
    parts = []
    if e:
        parts.append(f"E={e / 1e9:.1f} GPa")
    if fy:
        parts.append(f"fy={fy / 1e6:.1f} MPa")
    if rho:
        parts.append(f"rho={rho:.1f}")
    if ref.get("used_by"):
        parts.append("used by " + "+".join(str(u) for u in ref["used_by"]))

    def agrees(m: dict) -> bool:
        tol = opts.prop_tol_rel
        return _agree(e, m["E"], tol) and _agree(fy, m["sig_y"], tol) and _agree(rho, m["rho"], tol)

    def distance(m: dict) -> float:
        d = 0.0
        for a, b in ((e, m["E"]), (fy, m["sig_y"]), (rho, m["rho"])):
            if a and b is not None:
                d = max(d, abs(a - b) / a)
        return d

    seen: set[str] = set()
    cands: list[dict] = []
    if ref.get("catalogue_ref"):
        for m in materials:
            if m["ref"] == ref["catalogue_ref"] and m["ref"] not in seen:
                seen.add(m["ref"])
                cands.append(_cand(m, "catalogue", 0.0, "the reference's own catalogue entry"))
    for m in materials:
        if m["ref"] in seen or not agrees(m):
            continue
        if same_name(m["ref"], m.get("name"), key) or _eq(m.get("grade"), key):
            seen.add(m["ref"])
            cands.append(_cand(m, "name", 0.0, "same grade" if _eq(m.get("grade"), key) else "same name"))
    if len(key) >= 3:
        hits = [
            _cand(m, "match", distance(m), "grade in name, properties agree")
            for m in materials
            if m["ref"] not in seen
            and agrees(m)
            and (_contains(m["ref"], key) or _contains(m.get("name"), key) or _contains(m.get("grade"), key))
        ]
        for c in sorted(hits, key=lambda c: (c["distance"], str(c["ref"]))):
            if c["ref"] not in seen:
                seen.add(c["ref"])
                cands.append(c)
    alts = [_cand(m, None, 0.0, None) for m in sorted(materials, key=lambda m: str(m["ref"])) if m["ref"] not in seen]
    return _result(MATERIAL, ref, " ".join(parts), cands, alts[: opts.max_alternatives], False)


def match_references(
    references: dict,
    sections: Iterable[dict],
    materials: Iterable[dict],
    options: MatchOptions | None = None,
    *,
    require_gtype: bool = False,
) -> dict:
    """Match ``references`` -- ``{sections: [{key, type, dims_mm, catalogue_ref?, ...}], plates:
    [{key, thickness_mm, ...}], materials: [{key, E?, sig_y?, rho?, used_by?, ...}]}`` -- against
    catalogue ``sections`` / ``materials`` rows (the catalogue endpoints' row shape).

    ``{results: [{kind, key, describe, count, example, chosen, resolved, candidates,
    alternatives}], resolved, total}``, sections first, then plates, then materials. With
    ``require_gtype`` a section only counts as resolved when its chosen entry names a ``gtype``."""
    opts = options or MatchOptions()
    rows = [section_row(r) for r in sections if isinstance(r, dict) and r.get("ref")]
    profiles = [s for s in rows if not is_plate(s)]
    plates = [s for s in rows if is_plate(s)]
    mats = [material_row(r) for r in materials if isinstance(r, dict) and r.get("ref")]
    results = [match_section(r, profiles, opts, require_gtype=require_gtype) for r in references.get("sections") or []]
    results += [match_plate(r, plates, opts) for r in references.get("plates") or []]
    results += [match_material(r, mats, opts) for r in references.get("materials") or []]
    return {"results": results, "resolved": sum(1 for r in results if r["resolved"]), "total": len(results)}
