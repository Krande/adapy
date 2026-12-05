"""Match references against a scope's catalogue.

Standard library only (with :mod:`ada.assets.catalogue_dims`): the slim API image runs it. It is
also importable as ``ada.catalogue.match``.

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
3. ``match``     -- a section of the same type (spelling aliases folded) that is an EXACT match
   (below); a plate of the same thickness (``plate_tol_mm``); a material whose ref, name or grade
   contains the key;

and a material entry whose E, yield strength or density contradicts the reference's by more than
``prop_tol_rel`` is never offered. A section entry whose catalogue draws no solid (its ``geometry``
says ``draws_solid: false``) is never a candidate either, whatever agrees -- a member placed with it
would be invisible -- and is listed among the alternatives with a note saying so. Every entry offered
carries the row's ``geometry`` (how the catalogue draws the section) when it has one, for a client to
pass on to whatever places the section. The best candidate is ``chosen``; ``alternatives`` lists the other
entries of the same kind for a person to pick from: same section type first, closest first.

EXACT SECTION MATCH. A catalogue states a profile by the dimensions that define it -- one wall
thickness ``t`` for a hollow section, a diameter ``d`` for a tube -- and a reference by adapy's
``Section`` parameters. The row is completed the way adapy builds it
(:func:`ada.assets.catalogue_dims.section_dims`: ``t`` is ``t_w``, ``t_ftop`` and ``t_fbtn`` of a BOX, the
web ``t_w`` of an HP, the wall ``wt`` of a TUB; ``d`` is ``2 r``), then every dimension that
identifies the type (:data:`GOVERNING`) the reference states must be stated by the row and agree:
a thickness within ``max(thk_tol_mm, thk_tol_rel * value)``, any other dimension within
``max(dim_tol_mm, dim_tol_rel * value)``. So a box whose web and flanges differ never matches a
hollow section of one wall thickness, and a dimension only one side states is no agreement.

An entry of the same NAME is offered too, unless its dimensions contradict the reference (then it
is an alternative, its note saying where). Same-name entries rank: dimensions that agree, then any
mapped dimensions, then a ``gtype``, then ``ref`` order; the result's ``note`` says how many there
were and that the catalogue does not mark a project's own specs apart from shared ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from ada.assets.catalogue_dims import CatalogueError, section_dims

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

#: Per section type, the ``Section`` parameters that identify a profile: an exact match needs every
#: one of them the reference states. Left out: a T's ``w_btn`` / ``t_fbtn`` (adapy keeps the web
#: there, a catalogue the flange), a root radius, and an HP bulb flat's ``w_top`` (see
#: :func:`governing_dims`).
GOVERNING: dict[str, tuple[str, ...]] = {
    "I": ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn"),
    "BOX": ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn"),
    "UNP": ("h", "w_top", "t_w", "t_ftop"),
    "T": ("h", "w_top", "t_w", "t_ftop"),
    "HP": ("h", "w_top", "t_w"),
    "TUB": ("r", "wt"),
    "CIRC": ("r",),
    "FB": ("h", "w_top"),
}

#: The parameters that are a plate thickness, held to the thickness tolerance (a flat bar's
#: ``w_top`` is its thickness).
_THICKNESS = frozenset({"t_w", "t_ftop", "t_fbtn", "wt", "t"})


@dataclass(frozen=True)
class MatchOptions:
    """Tolerances and limits; the defaults are what the docstring above describes.

    ``thk_tol_mm`` / ``thk_tol_rel``: a thickness is held to 0.1 mm or 1 %, whichever is larger.
    Standard thickness series step by 0.3 mm or more (6 / 6.3, 12 / 12.5), which the outer
    dimensions' 0.5 mm would not tell apart; 0.1 mm still absorbs a metre-to-millimetre round trip
    and a catalogue's two-decimal storage."""

    dim_tol_mm: float = 0.5
    dim_tol_rel: float = 0.005
    thk_tol_mm: float = 0.1
    thk_tol_rel: float = 0.01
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
            ("thk_tol_mm", float),
            ("thk_tol_rel", float),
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
    attrs = row.get("attrs") if isinstance(row.get("attrs"), dict) else {}
    out = {
        "ref": row.get("ref"),
        "name": row.get("name"),
        "use": row.get("use"),
        "type": section.get("type"),
        "dims_mm": dims,
        "gtype": row.get("gtype") or section.get("gtype"),
        "geometry": row.get("geometry") if isinstance(row.get("geometry"), dict) else None,
        # the spec a row is in, and its words: a plate's only clue to its material
        "spec": row.get("spec") or attrs.get("spec") or row.get("owner"),
        "description": row.get("spec_description") or attrs.get("spec_description") or row.get("description"),
    }
    out["family"] = plate_family(out) if is_plate(out) else None
    return out


#: The note an entry whose catalogue draws no solid carries. Such an entry is never chosen, whatever
#: agrees: a member placed with it is invisible in the model (the source system draws it as wire
#: lines only, or nothing). It is still offered among the alternatives, saying so.
NO_GEOMETRY_NOTE = "draws no geometry: a member of it shows as wire lines only, or nothing"


def draws_nothing(s: dict) -> bool:
    """The catalogue says this entry draws no solid (``geometry.draws_solid`` false)."""
    g = s.get("geometry")
    return isinstance(g, dict) and g.get("draws_solid") is False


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


# The order alternatives are offered in. A person picks from them when nothing matched and takes the
# first plausible one, so plain reference order put scratch and placeholder entries first. Plates:
# those that state a thickness, nearest first; materials: those that state properties, nearest first,
# steel grades before other names; placeholder-looking names last.

_REPEATED = re.compile(r"(.)\1{3,}")
_GRADE = re.compile(r"(?:^|[^A-Z0-9])(?:S|GR\.?|GRADE|NV-?[A-Z]{0,2}|[ADE]H)\s*-?\d{2,3}(?![0-9])")


def looks_placeholder(ref: Any) -> bool:
    """A reference whose last segment repeats one character four times or more, or holds no letter
    or digit at all."""
    tail = str(ref or "").rstrip("/").rsplit("/", 1)[-1]
    return bool(_REPEATED.search(tail)) or not any(ch.isalnum() for ch in tail)


def looks_grade(m: dict) -> bool:
    """A material row that states a grade, or whose ref or name names a steel grade."""
    if m.get("grade"):
        return True
    return any(_GRADE.search(str(v or "").upper()) for v in (m.get("ref"), m.get("name")))


#: Words a catalogue uses for a plate of a material other than structural steel. A plate row states no
#: material of its own, only the spec it is in, so the spec's words are what there is to go on.
_NON_STEEL = (
    ("aluminium", re.compile(r"\bALU\b|ALUMIN|\bAL[-_ ]|\b(?:1050A?|5083|5754|6061|6082)\b")),
    ("stainless", re.compile(r"STAINLESS|\bSS[-_ ]?3\d\d|\b31[06]L?\b|DUPLEX|\b254\s?SMO")),
    ("composite", re.compile(r"\bGRP\b|\bFRP\b|COMPOSITE|FIBRE|FIBER")),
)


def plate_family(s: dict) -> str | None:
    """The material family a plate row's catalogue words name -- ``steel`` for a structural steel
    grade, ``aluminium`` / ``stainless`` / ``composite``, or None when they name none."""
    text = " ".join(str(s.get(k) or "") for k in ("ref", "name", "spec", "description")).upper()
    for family, words in _NON_STEEL:
        if words.search(text):
            return family
    return "steel" if _GRADE.search(text) else None


def family_of_props(E: float | None) -> str | None:
    """The material family a modulus says: steel (about 200 GPa), aluminium (about 70 GPa)."""
    if E is None:
        return None
    if 180e9 <= E <= 230e9:
        return "steel"
    if 60e9 <= E <= 80e9:
        return "aluminium"
    return None


def _family_clash(s: dict, family: str | None) -> bool:
    """The row's family is known and is not the reference's (a stainless plate is not a carbon steel
    one, nor the other way round)."""
    own = s.get("family")
    return bool(family and own and own != family)


def plate_alt_rank(s: dict, t: float | None, family: str | None = None) -> tuple:
    st = s["dims_mm"].get("t")
    gap = abs(st - t) if st is not None and t is not None else 0.0
    return (_family_clash(s, family), st is None, gap, looks_placeholder(s["ref"]), str(s["ref"]))


def material_alt_rank(need: tuple[float | None, float | None, float | None], m: dict) -> tuple:
    stated = list(zip(need, (m["E"], m["sig_y"], m["rho"])))
    has_props = any(b is not None for _, b in stated)
    # A property the reference states and the row does not counts as a full miss.
    distance = max((abs(a - b) / a if b is not None else 1.0 for a, b in stated if a), default=0.0)
    return (not has_props, distance, not looks_grade(m), looks_placeholder(m["ref"]), str(m["ref"]))


def completed_dims(stype: str, dims: dict[str, float]) -> dict[str, float]:
    """``dims`` in ``Section`` parameters, completed as adapy builds a section of ``stype``
    (:func:`ada.assets.catalogue_dims.section_dims`); as given when that cannot complete them."""

    try:
        return section_dims(stype, dims)
    except CatalogueError:
        return dict(dims)


def _tol(key: str, stype: str, value: float, opts: MatchOptions) -> float:
    if key in _THICKNESS or (stype == "FB" and key == "w_top"):
        return max(opts.thk_tol_mm, opts.thk_tol_rel * abs(value))
    return max(opts.dim_tol_mm, opts.dim_tol_rel * abs(value))


def _is_bulb(need: dict[str, float], opts: MatchOptions) -> bool:
    """An HP whose flange is no plate of the web's thickness: a bulb flat (adapy's HP180x10), not an
    angle (``L100x10``)."""
    t_w, t_f = need.get("t_w"), need.get("t_ftop")
    return t_w is not None and t_f is not None and abs(t_f - t_w) > _tol("t_w", "HP", t_w, opts)


def governing_dims(stype: str, need: dict[str, float], opts: MatchOptions) -> tuple[str, ...]:
    """The dimensions of ``need`` an exact match must agree on: :data:`GOVERNING` for the type that
    ``need`` states (every dimension it states for a type not listed). A bulb flat is identified by
    its depth and web (EN 10067's ``HP h x t``); its width is stated overall by one catalogue and as
    the bulb's overhang by another, so it is only held as an upper bound (:func:`compare_dims`)."""
    keys = GOVERNING.get(stype)
    if keys is None:
        return tuple(need)
    if stype == "HP" and _is_bulb(need, opts):
        keys = tuple(k for k in keys if k != "w_top")
    return tuple(k for k in keys if k in need)


@dataclass(frozen=True)
class DimsCheck:
    """How a catalogue row's dimensions agree with a reference's.

    ``exact``: every governing dimension stated by both and within tolerance (at least
    ``min(min_dims, governing)`` of them). ``worst``: the largest relative miss. ``score``: the
    ranking, the sum of relative misses, a dimension the row does not state counting 1 -- so a
    thickness off by a step (8 vs 10: 0.25) weighs more than an outer size off by one (150 vs 160:
    0.07). ``misses``: what disagrees, for a person."""

    exact: bool
    worst: float
    score: float
    compared: int
    misses: tuple[str, ...]


def compare_dims(stype: str, need: dict[str, float], cand: dict[str, float], opts: MatchOptions) -> DimsCheck:
    """``need`` (a reference's ``Section`` parameters, mm) against ``cand`` (a catalogue row's,
    completed by :func:`completed_dims`), both of section type ``stype``.

    A flat bar's depth and width are a pair: which of its two parameters a catalogue calls the
    depth differs between catalogues (and between projects), so the row is also compared turned
    a quarter, and the better reading counts."""
    check = _compare_dims(stype, need, cand, opts)
    if stype == "FB" and not check.exact and cand.get("h") is not None and cand.get("w_top") is not None:
        turned = {**cand, "h": cand["w_top"], "w_top": cand["h"], "w_btn": cand["h"]}
        other = _compare_dims(stype, need, turned, opts)
        if other.exact or other.score < check.score:
            return other
    return check


def _compare_dims(stype: str, need: dict[str, float], cand: dict[str, float], opts: MatchOptions) -> DimsCheck:
    keys = governing_dims(stype, need, opts)
    worst = score = 0.0
    compared = 0
    misses: list[str] = []
    for k in keys:
        v = need[k]
        if cand.get(k) is None:
            score += 1.0
            misses.append(f"{k} not stated")
            continue
        compared += 1
        diff = abs(cand[k] - v)
        rel = diff / abs(v) if v else diff
        worst, score = max(worst, rel), score + rel
        if diff > _tol(k, stype, v, opts):
            misses.append(f"{k} {_fmt(cand[k])} (needs {_fmt(v)})")
    if stype == "HP" and "w_top" not in keys and need.get("w_top") is not None and cand.get("w_top") is not None:
        if cand["w_top"] > need["w_top"] + _tol("w_top", stype, need["w_top"], opts):
            score += (cand["w_top"] - need["w_top"]) / need["w_top"]
            misses.append(f"w_top {_fmt(cand['w_top'])} (a bulb flat {_fmt(need['w_top'])} wide at most)")
    exact = bool(keys) and not misses and compared >= min(opts.min_dims, len(keys))
    return DimsCheck(exact, worst, score, compared, tuple(misses))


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
            needs_gtype: bool, gtype_fallback: str | None = None, note: str | None = None) -> dict:  # fmt: skip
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
        "note": note,
    }


# --- what each offered entry is ------------------------------------------------------------------
#
# Every candidate and alternative carries ``params``: the catalogue row's own parameters in the
# reference's naming (a section's COMPLETED as the matcher compares them: BOX ``t`` -> ``t_w`` /
# ``t_ftop`` / ``t_fbtn``, TUB ``d``/``t`` -> ``r``/``wt``, the HP web ...), and ``differs``: the
# parameters that disagree with the reference beyond the matcher's tolerance (``type`` for a row of
# another type). A client compares an entry with the reference at a glance; one that predates the
# field shows nothing.


def _section_params(s: dict, stype: str, need: dict[str, float], opts: MatchOptions) -> dict:
    st = canon_type(s.get("type"))
    dims = completed_dims(st, s["dims_mm"]) if s["dims_mm"] else {}
    differs = ["type"] if stype and st and st != stype else []  # a row with no type is not "another type"
    if st == stype:
        differs += [
            k for k, v in dims.items() if need.get(k) is not None and abs(v - need[k]) > _tol(k, stype, need[k], opts)
        ]
    return {"type": s.get("type"), "dims_mm": dims, "differs": differs}


def _plate_params(s: dict, t: float | None, opts: MatchOptions, family: str | None = None) -> dict:
    st = s["dims_mm"].get("t")
    differs = ["t"] if t is not None and st is not None and abs(st - t) > opts.plate_tol_mm else []
    if _family_clash(s, family):
        differs.append("material")
    out = {"type": "PLATE", "dims_mm": {"t": st} if st is not None else {}, "differs": differs}
    if s.get("family"):
        out["material_family"] = s["family"]
    return out


def _material_params(need: tuple[float | None, float | None, float | None], m: dict, opts: MatchOptions) -> dict:
    props = {"E_Pa": m["E"], "sig_y_Pa": m["sig_y"], "rho_kg_m3": m["rho"]}
    differs = [k for k, a in zip(props, need) if not _agree(a, props[k], opts.prop_tol_rel)]
    return {**{k: v for k, v in props.items() if v is not None}, "differs": differs}


def _attach(entries: list[dict], rows: list[dict], params: Callable[[dict], dict]) -> None:
    by_ref = {r["ref"]: r for r in rows}
    for e in entries:
        row = by_ref.get(e["ref"])
        if row is not None:
            e["params"] = params(row)
            if row.get("geometry"):
                e["geometry"] = row["geometry"]


def _tie_note(key: str, n: int, how: str) -> str | None:
    if n < 2:
        return None
    return (f"{n} catalogue entries are named {key}; ranked by {how}, then ref order (the catalogue does "
            "not mark a project's own specs apart from shared ones)")  # fmt: skip


# --- per kind ------------------------------------------------------------------------------------


def match_section(ref: dict, profiles: list[dict], opts: MatchOptions, *, require_gtype: bool = False) -> dict:
    key, typ = str(ref.get("key") or ""), ref.get("type")
    dims = {k: float(v) for k, v in (ref.get("dims_mm") or {}).items() if _num(v) is not None}
    describe = (f"{typ or ''} " + " ".join(f"{k}={_fmt(v)}" for k, v in dims.items())).strip()
    seen: set[str] = set()
    cands: list[dict] = []
    blank = {s["ref"] for s in profiles if draws_nothing(s)}
    if ref.get("catalogue_ref"):
        for s in profiles:
            if s["ref"] == ref["catalogue_ref"] and s["ref"] not in seen and s["ref"] not in blank:
                seen.add(s["ref"])
                cands.append(
                    _cand(s, "catalogue", 0.0, "the reference's own catalogue entry", ref.get("catalogue_gtype"))
                )
    stype = canon_type(typ)
    need = completed_dims(stype, dims) if dims else {}
    checks: dict[str, DimsCheck] = {}

    def check(s: dict) -> DimsCheck | None:
        """The row's agreement with the reference, or None when either side states no dimensions
        or the row is of another type."""
        if not need or not s["dims_mm"] or canon_type(s.get("type")) != stype:
            return None
        if s["ref"] not in checks:
            checks[s["ref"]] = compare_dims(stype, need, completed_dims(stype, s["dims_mm"]), opts)
        return checks[s["ref"]]

    # Same name: offered unless its dimensions contradict the reference's.
    named, contradicted = [], []
    for s in profiles:
        if s["ref"] in seen or s["ref"] in blank or not same_name(s["ref"], s.get("name"), key):
            continue
        c = check(s)
        if c is not None and c.misses:
            contradicted.append((s, c))
            continue
        rank = (0 if c is not None and c.exact else 1 if s["dims_mm"] else 2, 0 if s.get("gtype") else 1, str(s["ref"]))
        named.append((rank, s, c))
    for _, s, c in sorted(named, key=lambda x: x[0]):
        seen.add(s["ref"])
        note = "same name, dimensions agree" if c is not None and c.exact else "same name"
        cands.append(_cand(s, "name", 0.0, note))
    tie = _tie_note(key, len(named), "dimensions that agree, then mapped dimensions, then a gtype")

    by_dims = []
    for s in profiles:
        if s["ref"] in seen or s["ref"] in blank:
            continue
        c = check(s)
        if c is not None and c.exact:
            by_dims.append(_cand(s, "match", c.worst, f"{stype}, {c.compared} dimensions within tolerance"))
    for c in sorted(by_dims, key=lambda c: (c["distance"], str(c["ref"]))):
        seen.add(c["ref"])
        cands.append(c)

    # The rest, for a person: same type and closest first, a same-name entry that contradicts the
    # reference saying where.
    contra = {s["ref"]: c for s, c in contradicted}

    def alt_rank(s: dict) -> tuple:
        c = check(s)
        return (canon_type(s.get("type")) != stype, c is None, c.score if c else 0.0, str(s["ref"]))

    alts = []
    for s in sorted((s for s in profiles if s["ref"] not in seen), key=alt_rank)[: opts.max_alternatives]:
        c = check(s)
        if c is None:
            alts.append(_cand(s, None, 0.0, NO_GEOMETRY_NOTE if s["ref"] in blank else None))
            continue
        why = "; ".join(c.misses)
        note = f"same name, but {why}" if s["ref"] in contra else why or None
        if s["ref"] in blank:
            note = f"{NO_GEOMETRY_NOTE}; {note}" if note else NO_GEOMETRY_NOTE
        alts.append(_cand(s, None, c.score, note))
    _attach(cands + alts, profiles, lambda s: _section_params(s, stype, need, opts))
    return _result(SECTION, ref, describe, cands, alts, require_gtype, ref.get("catalogue_gtype"), tie)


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

    # The material the plate is of (the reference's ``material_family``): a plate of another material
    # is never a match, whatever its thickness or name -- only an alternative, after those of its own.
    family = ref.get("material_family")
    contra: dict[str, str] = {}
    for s in plates:
        if _family_clash(s, family):
            contra[s["ref"]] = f"a {s['family']} plate, the reference is {family}"

    def agrees(s: dict) -> bool | None:
        st = s["dims_mm"].get("t")
        return None if t is None or st is None else abs(st - t) <= opts.plate_tol_mm

    named = []
    for s in plates:
        if s["ref"] in seen or s["ref"] in contra or not same_name(s["ref"], s.get("name"), key):
            continue
        a = agrees(s)
        if a is False:
            contra[s["ref"]] = f"same name, but t {_fmt(s['dims_mm']['t'])} (needs {_fmt(t)})"
            continue
        named.append(((0 if a else 1, 0 if s.get("gtype") else 1, str(s["ref"])), s, a))
    for _, s, a in sorted(named, key=lambda x: x[0]):
        seen.add(s["ref"])
        cands.append(_cand(s, "name", 0.0, "same name, thickness agrees" if a else "same name"))
    tie = _tie_note(key, len(named), "a thickness that agrees, then a gtype")
    if t is not None:
        for s in sorted(plates, key=lambda s: str(s["ref"])):
            if s["ref"] not in seen and s["ref"] not in contra and agrees(s):
                seen.add(s["ref"])
                cands.append(_cand(s, "match", 0.0, f"t={_fmt(t)}"))
    alts = [_cand(s, None, 0.0, contra.get(s["ref"])) for s in sorted(plates, key=lambda s: plate_alt_rank(s, t, family))
            if s["ref"] not in seen]  # fmt: skip
    alts = alts[: opts.max_alternatives]
    _attach(cands + alts, plates, lambda s: _plate_params(s, t, opts, family))
    return _result(PLATE, ref, describe, cands, alts, False, note=tie)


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
    alts = [
        _cand(m, None, 0.0, None)
        for m in sorted(materials, key=lambda m: material_alt_rank((e, fy, rho), m))
        if m["ref"] not in seen
    ]
    alts = alts[: opts.max_alternatives]
    _attach(cands + alts, materials, lambda m: _material_params((e, fy, rho), m, opts))
    return _result(MATERIAL, ref, " ".join(parts), cands, alts, False)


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
    alternatives, note}], resolved, total}``, sections first, then plates, then materials. With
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
