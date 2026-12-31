"""A kernel-free, lazily-streaming STEP (ISO-10303-21 / Part-21) reader.

This is the read-side counterpart to :mod:`ada.cadit.step.write.ap242_stream`.
It parses the analytic B-rep vocabulary that the streaming emitter produces
(``PLANE`` / ``CYLINDRICAL_SURFACE`` faces bound by ``LINE`` / ``CIRCLE`` edge
loops) and yields one adapy :class:`~ada.geom.Geometry` per ``MANIFOLD_SOLID_BREP``
*as it is encountered*. The caller can feed each ``Geometry`` straight to
``active_backend().build(geom)`` for tessellation and drop it again — so peak
memory tracks a single solid rather than the whole model.

Why not OpenCascade's ``STEPControl_Reader``? It materialises every root shape
into one in-memory compound (plus the reader's transfer maps) before anything
can be tessellated — that is the source of the OOM when re-reading a large
(e.g. 700 MB+) emitted STEP file. Why not a third-party C/C++ lazy reader
(STEPcode's ``cllazyfile``)? The two hard problems it solves — a general
EXPRESS-schema-bound parser and a lazy instance offset-index — are unnecessary
here: we only need a tiny fixed entity vocabulary, and the emitter writes each
solid's entity closure contiguously and bottom-up (definitions precede
references within the solid's block). That locality lets a *single forward
pass* with a per-solid entity pool that is cleared at each solid boundary do
the job in pure Python, with no kernel and no global index.

``local_pool=True`` (the default) relies on that locality. For arbitrary STEP
where entities are shared across solids (global point tables, forward
references), pass ``local_pool=False`` to keep the full entity pool for the
duration of the read.

Coverage is intentionally scoped to the emitter's vocabulary; unsupported
surface/curve types raise so the caller can fall back to the OCC reader.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Stage 0 memory-attribution probe (env-gated; zero cost unless enabled).
#
# Set ``ADA_STEP_STREAM_MEM_PROBE=1`` to print a per-stage RSS breakdown of the
# streaming reader's parent process: how much resident memory is the file mmap
# (reclaimable, file-backed), the spilled id/offset index tmpfiles, anonymous
# Python heap, plus a sizing of the ``colour_map`` / ``tmap`` dicts. This is the
# measurement that decides where the ~2.1 GB parent peak actually lives before
# we optimise (see internal notes: cut peak parent RSS of STEP->GLB).
# ---------------------------------------------------------------------------
import bisect
import math
import os as _os
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, NamedTuple

from ada.cad.step_members import step_text
from ada.config import logger

# Positional read, portable to Windows. POSIX os.pread is thread-safe and doesn't disturb a shared
# offset; Windows has no os.pread, so fall back to seek+read serialized by a lock (mirrors
# sesam.results.byte_source.FileByteSource).
_HAS_PREAD = hasattr(_os, "pread")
_PREAD_LOCK = threading.Lock()


def _pread(fd: int, length: int, offset: int) -> bytes:
    if _HAS_PREAD:
        return _os.pread(fd, length, offset)
    with _PREAD_LOCK:
        _os.lseek(fd, offset, _os.SEEK_SET)
        return _os.read(fd, length)


def _mem_probe_enabled() -> bool:
    return _os.environ.get("ADA_STEP_STREAM_MEM_PROBE", "") not in ("", "0", "false", "no")


def _deep_size(obj, _seen=None) -> int:
    """Best-effort deep byte size of the nested dict/list/tuple/ndarray structures
    the reader holds (``tmap``, ``colour_map``). Counts numpy buffers by ``nbytes``
    and walks containers once (id-deduped). Not exact, but good enough to rank."""
    import sys

    if _seen is None:
        _seen = set()
    oid = id(obj)
    if oid in _seen:
        return 0
    _seen.add(oid)
    total = sys.getsizeof(obj, 0)
    try:
        import numpy as _np

        if isinstance(obj, _np.ndarray):
            return int(obj.nbytes) + sys.getsizeof(obj, 0)
    except Exception:  # noqa: BLE001
        pass
    if isinstance(obj, dict):
        for k, v in obj.items():
            total += _deep_size(k, _seen) + _deep_size(v, _seen)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for it in obj:
            total += _deep_size(it, _seen)
    return total


def _smaps_attribution(step_path=None, idx_paths=()):
    """Return ``(file_mmap_kb, index_kb, anon_kb, rollup_rss_kb)`` by parsing
    ``/proc/self/smaps`` (per-mapping ``Rss``) and ``/proc/self/smaps_rollup``
    (process total). Linux-only; returns zeros where unavailable."""
    file_mmap = index = anon = 0
    step_real = None
    try:
        if step_path is not None:
            step_real = _os.path.realpath(str(step_path))
    except Exception:  # noqa: BLE001
        step_real = str(step_path) if step_path is not None else None
    idx_set = {str(p) for p in (idx_paths or ())}
    _hdr = re.compile(r"^[0-9a-fA-F]+-[0-9a-fA-F]+ ")
    try:
        with open("/proc/self/smaps", "r") as fh:
            cur = None  # current mapping's pathname
            for line in fh:
                if _hdr.match(line):
                    # mapping header: "addr-addr perms off dev inode  pathname"
                    parts = line.split()
                    cur = parts[5] if len(parts) >= 6 else ""
                elif line.startswith("Rss:"):
                    kb = int(line.split()[1])
                    if not kb:
                        continue
                    name = cur or ""
                    if step_real is not None and (name == step_real or name.endswith(".stp") or name.endswith(".step")):
                        file_mmap += kb
                    elif name in idx_set or name.endswith(".ada_idx_ids") or name.endswith(".ada_idx_offs"):
                        index += kb
                    elif name == "" or name.startswith("[heap]") or name.startswith("[stack]") or name == "[anon]":
                        anon += kb
    except OSError:
        pass
    rollup = 0
    try:
        with open("/proc/self/smaps_rollup", "r") as fh:
            for line in fh:
                if line.startswith("Rss:"):
                    rollup = int(line.split()[1])
                    break
    except OSError:
        pass
    return file_mmap, index, anon, rollup


def _mem_probe(label: str, *, step_path=None, idx_paths=(), sized=None) -> None:
    """Print a one-line RSS attribution for ``label`` when the probe env is set."""
    if not _mem_probe_enabled():
        return
    file_mmap, index, anon, rollup = _smaps_attribution(step_path, idx_paths)
    extra = ""
    if sized:
        sizes = {name: _deep_size(obj) for name, obj in sized.items() if obj is not None}
        extra = "  " + "  ".join(f"{n}={v / 1e6:.1f}MB" for n, v in sizes.items())
    logger.warning(
        "[MEMPROBE] %-26s rss=%6.0fMB  file_mmap=%6.0fMB  index=%5.0fMB  anon=%6.0fMB%s",
        label,
        rollup / 1024.0,
        file_mmap / 1024.0,
        index / 1024.0,
        anon / 1024.0,
        extra,
    )


from ada.geom import Geometry  # noqa: E402
from ada.geom.booleans import BooleanResult, BoolOpEnum  # noqa: E402
from ada.geom.curves import (  # noqa: E402
    BSplineCurveFormEnum,
    BSplineCurveWithKnots,
    Circle,
    CompositeCurve,
    CompositeCurveSegment,
    EdgeCurve,
    EdgeLoop,
    Ellipse,
    GeometricCurveSet,
    Hyperbola,
    KnotType,
    Line,
    OffsetCurve3D,
    OrientedEdge,
    Parabola,
    PCurve,
    PointOnCurve,
    PolyLine,
    PolyLoop,
    RationalBSplineCurveWithKnots,
    TrimmedCurve,
)
from ada.geom.direction import Direction  # noqa: E402
from ada.geom.placement import Axis1Placement, Axis2Placement3D  # noqa: E402
from ada.geom.points import Point  # noqa: E402
from ada.geom.solids import (  # noqa: E402
    Box,
    Cone,
    Cylinder,
    ExtrudedAreaSolid,
    FacetedBrep,
    RevolvedAreaSolid,
    Sphere,
    Torus,
)
from ada.geom.surfaces import (  # noqa: E402
    AdvancedFace,
    ArbitraryProfileDef,
    BSplineSurfaceForm,
    BSplineSurfaceWithKnots,
    ClosedShell,
    ConicalSurface,
    CurveBoundedPlane,
    CylindricalSurface,
    FaceBound,
    OffsetSurface,
    OpenShell,
    Plane,
    PointOnSurface,
    RationalBSplineSurfaceWithKnots,
    RectangularCompositeSurface,
    RectangularTrimmedSurface,
    ShellBasedSurfaceModel,
    SphericalSurface,
    SurfaceOfLinearExtrusion,
    SurfaceOfRevolution,
    ToroidalSurface,
    TriangulatedFaceSet,
)

__all__ = ["stream_read_step", "StepStreamUnsupported"]


class StepStreamUnsupported(NotImplementedError):
    """Raised when the file uses an entity outside the streaming reader's scope.

    Signals the caller to fall back to the full OCC ``STEPControl_Reader``."""


# --------------------------------------------------------------------------- #
# Part-21 tokenizing
# --------------------------------------------------------------------------- #
class _Ref:
    """A reference to another instance (``#42``)."""

    __slots__ = ("id",)

    def __init__(self, i: int):
        self.id = i

    def __repr__(self):
        return f"#{self.id}"


class _Enum:
    """An enumeration / logical value (``.T.``, ``.UNSPECIFIED.``)."""

    __slots__ = ("name",)

    def __init__(self, name: str):
        self.name = name

    def __repr__(self):
        return f".{self.name}."


_STAR = object()  # '*' — derived/redundant value
_DOLLAR = object()  # '$' — unset optional value

# STEP presentation-style colour resolution: a STYLED_ITEM points at a geometric
# item (the solid root) and a style tree that bottoms out in COLOUR_RGB or a named
# DRAUGHTING_PRE_DEFINED_COLOUR. We walk the style references generically rather than
# hard-coding the SURFACE_STYLE_USAGE→…→FILL_AREA_STYLE_COLOUR chain (writers vary).
_PREDEFINED_COLOURS = {
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 1.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "yellow": (1.0, 1.0, 0.0),
    "magenta": (1.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "black": (0.0, 0.0, 0.0),
    "white": (1.0, 1.0, 1.0),
}


def _iter_refs(args):
    """Yield referenced instance ids from a (possibly nested) parsed arg list."""
    for v in args:
        if isinstance(v, _Ref):
            yield v.id
        elif isinstance(v, (list, tuple)):
            yield from _iter_refs(v)


def _find_colour(pool_get, ref_id: int, depth: int = 0, seen: set | None = None):
    """Walk an entity's style reference tree collecting the first colour (``COLOUR_RGB`` or a
    pre-defined colour name) and the first ``SURFACE_STYLE_TRANSPARENT`` transparency. Returns
    ``(r, g, b, a)`` in 0..1 (a = 1 − transparency, default 1.0 = opaque), or ``None`` when no
    colour is found. BFS so a colour and its sibling transparency are both reached (mirrors
    step2glb's styles.rs find_color)."""
    from collections import deque

    queue: deque[tuple[int, int]] = deque([(ref_id, 0)])
    seen = set()
    rgb = None
    transparency = None
    while queue:
        rid, d = queue.popleft()
        if d > 12 or rid in seen:
            continue
        seen.add(rid)
        rec = pool_get(rid)
        if rec is None:
            continue
        t = rec.type
        if t == "COLOUR_RGB" and rgb is None:
            a = rec.args
            try:
                rgb = (float(a[1]), float(a[2]), float(a[3]))
            except Exception:  # noqa: BLE001
                rgb = None
        elif t in ("DRAUGHTING_PRE_DEFINED_COLOUR", "PRE_DEFINED_COLOUR") and rgb is None:
            name = rec.args[0] if rec.args and isinstance(rec.args[0], str) else ""
            rgb = _PREDEFINED_COLOURS.get(name.strip().lower())
        elif t == "SURFACE_STYLE_TRANSPARENT" and transparency is None:
            for v in rec.args:
                try:
                    transparency = float(v)
                    break
                except (TypeError, ValueError):
                    continue
        else:
            for cid in _iter_refs(rec.args):
                queue.append((cid, d + 1))
        if rgb is not None and transparency is not None:
            break
    if rgb is None:
        return None
    # ISO 10303-46: transparency 0 = opaque, 1 = fully transparent.
    alpha = 1.0 if transparency is None else max(0.0, min(1.0, 1.0 - transparency))
    return (rgb[0], rgb[1], rgb[2], alpha)


def _build_colour_map(pool_get, styled_ids: list[int]) -> dict[int, tuple]:
    """Map ``geometric_item_id -> (r, g, b)`` from every STYLED_ITEM. Only the style
    references are searched (not the item itself) so we don't walk the huge geometry
    tree looking for a colour."""
    cmap: dict[int, tuple] = {}
    for sid in styled_ids:
        rec = pool_get(sid)
        if rec is None or rec.type != "STYLED_ITEM" or len(rec.args) < 3:
            continue
        item = rec.args[2]
        if not isinstance(item, _Ref) or item.id in cmap:
            continue
        styles = rec.args[1]
        for rid in _iter_refs(styles if isinstance(styles, (list, tuple)) else [styles]):
            col = _find_colour(pool_get, rid)
            if col is not None:
                cmap[item.id] = col
                break
    return cmap


def _as_color(rgb):
    if rgb is None:
        return None
    from ada.visit.colors import Color

    return Color(*rgb)


# --------------------------------------------------------------------------- #
# STEP assembly-instance transforms (kernel-free).
#
# A MANIFOLD_SOLID_BREP authored in a sub-assembly's *local* frame is positioned
# in the world by a chain of placement relationships:
#
#   solid  --(item of)-->  ADVANCED_BREP_SHAPE_REPRESENTATION (geom rep)
#   geom rep  <--SHAPE_REPRESENTATION_RELATIONSHIP-->  placement SHAPE_REPRESENTATION
#   placement rep == rep_1 of a CONTEXT_DEPENDENT_SHAPE_REPRESENTATION's complex
#       rep_rel = ( REPRESENTATION_RELATIONSHIP($,$,rep_1,rep_2)
#                   REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#IDT)
#                   SHAPE_REPRESENTATION_RELATIONSHIP() )
#   IDT = ITEM_DEFINED_TRANSFORMATION($,$,item_1,item_2)   item_1 in rep_1 (child),
#       item_2 in rep_2 (parent), both AXIS2_PLACEMENT_3D.
#   T_edge = inv(M(item_1)) @ M(item_2)   maps child(rep_1) coords -> parent(rep_2).
#   recurse rep_2 (it is rep_1 of its own CDSR edge) up to a root rep; accumulate
#   T_world = T_parent @ T_edge (root-most leftmost). A rep that is rep_1 of N edges
#   yields N world matrices -> N placed instances of the solid.
#
# The algorithm is validated against OpenCascade's STEPControl_Reader to 1e-9.
# A flat/baked file (e.g. adapy's own emitter) has no standalone SRR and identity
# IDTs, so place_rep falls back to the geom rep, there are no edges, and every solid
# yields a single identity (None) transform — a no-op for existing flat reads.
# --------------------------------------------------------------------------- #
def _axis2_args(pool_get, rid: int):
    """Return (location, axis|None, ref|None) raw 3-tuples from an AXIS2_PLACEMENT_3D id."""
    import numpy as np

    rec = pool_get(rid)
    if rec is None or rec.type != "AXIS2_PLACEMENT_3D":
        return None

    def _coords(arg):
        if not isinstance(arg, _Ref):
            return None
        sub = pool_get(arg.id)
        if sub is None or not sub.args:
            return None
        c = sub.args[1] if len(sub.args) > 1 else None  # ('', (x,y,z))
        if not isinstance(c, (list, tuple)):
            return None
        try:
            return np.asarray([float(x) for x in c], dtype=float)
        except (TypeError, ValueError):
            return None

    a = rec.args
    loc = _coords(a[1]) if len(a) > 1 else None
    if loc is None:
        return None
    axis = _coords(a[2]) if len(a) > 2 else None
    ref = _coords(a[3]) if len(a) > 3 else None
    return loc, axis, ref


def _axis2_to_matrix(loc, axis, ref):
    """Build a 4x4 placement matrix from an AXIS2_PLACEMENT_3D (STEP defaults for
    unset axis/ref). Validated vs OCC to 1e-9."""
    import numpy as np

    def _norm(v):
        n = float(np.linalg.norm(v))
        return v / n if n > 1e-12 else v

    z = _norm(axis if axis is not None else np.asarray([0.0, 0.0, 1.0]))
    x = ref if ref is not None else np.asarray([1.0, 0.0, 0.0])
    x = _norm(x - float(np.dot(x, z)) * z)
    y = np.cross(z, x)
    m = np.eye(4)
    m[:3, 0] = x
    m[:3, 1] = y
    m[:3, 2] = z
    m[:3, 3] = loc
    return m


def _placement_matrix(pool_get, rid: int):
    """4x4 matrix for an AXIS2_PLACEMENT_3D id, or identity if unresolvable."""
    import numpy as np

    parts = _axis2_args(pool_get, rid)
    if parts is None:
        return np.eye(4)
    return _axis2_to_matrix(*parts)


def _vector(pool_get, ref, default=None):
    """The three numbers of a CARTESIAN_POINT or DIRECTION a record refers to, or ``default``."""
    import numpy as np

    rec = pool_get(ref.id) if isinstance(ref, _Ref) else None
    c = rec.args[1] if rec is not None and isinstance(rec.args, list) and len(rec.args) > 1 else None
    return np.asarray([float(x) for x in c], dtype=float) if isinstance(c, (list, tuple)) and len(c) == 3 else default


class _Places:
    """The 4x4 matrices of placements, to ask whether one is among them, up to rounding. Each is known by one number,
    a weighted sum of its entries, and those numbers are sorted: a matrix is compared only with the few of about the
    same number, however many there are."""

    #: Weights without a pattern, so that places in a grid or a circle have numbers of their own.
    _WEIGHTS = tuple(math.sqrt(p) % 1.0 + 0.1 for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37))

    def __init__(self, matrices=()):
        self._numbers: list[float] = []
        self._matrices: list = []
        for m in matrices:
            self.add(m)

    def _number(self, m) -> float:
        return sum(w * v for w, v in zip(self._WEIGHTS, m[:3].ravel().tolist()))

    def add(self, m) -> None:
        number = self._number(m)
        at = bisect.bisect_right(self._numbers, number)
        self._numbers.insert(at, number)
        self._matrices.insert(at, m)

    @staticmethod
    def _same(m, other, near: float) -> bool:
        return bool(abs(m - other).max() <= near)

    def __contains__(self, m) -> bool:
        near = 1e-7 * (1.0 + float(abs(m).max()))
        number, reach = self._number(m), 1.001 * near * sum(self._WEIGHTS)
        first = bisect.bisect_left(self._numbers, number - reach)
        last = bisect.bisect_right(self._numbers, number + reach)
        return any(self._same(m, self._matrices[k], near) for k in range(first, last))


def _operator_matrix(pool_get, rec):
    """4x4 matrix of a CARTESIAN_TRANSFORMATION_OPERATOR_3D record (turned, moved, scaled alike in all directions, and
    mirrored where its third axis says so), or None for a record of another type."""

    if rec.type == _COMPLEX:
        parts = [rec.args.get(f"CARTESIAN_TRANSFORMATION_OPERATOR{end}") for end in ("", "_3D")]
        args = parts[0] + parts[1] if all(parts) else ()
    else:
        args = rec.args if rec.type == "CARTESIAN_TRANSFORMATION_OPERATOR_3D" else ()
    if len(args) < 5:
        return None
    axis1, axis2, origin, scale, axis3 = args[-5:]
    origin = _vector(pool_get, origin)
    if origin is None:
        return None
    z = _vector(pool_get, axis3)
    m = _axis2_to_matrix(origin, z, _vector(pool_get, axis1))
    if (y := _vector(pool_get, axis2)) is not None and float(y @ m[:3, 1]) < 0.0:
        m[:3, 1] = -m[:3, 1]
    m[:3, :3] *= float(scale) if isinstance(scale, (int, float)) else 1.0
    return m


def _cdsr_rep_rel(pool_get, cdsr_rec):
    """For a CONTEXT_DEPENDENT_SHAPE_REPRESENTATION, return its complex rep_rel record
    (the one carrying REPRESENTATION_RELATIONSHIP + ..._WITH_TRANSFORMATION), or None."""
    if not cdsr_rec.args or not isinstance(cdsr_rec.args[0], _Ref):
        return None
    rec = pool_get(cdsr_rec.args[0].id)
    if rec is None or rec.type != _COMPLEX or not isinstance(rec.args, dict):
        return None
    return rec


def _rep_rel_edge(pool_get, rep_rel_rec):
    """Extract (rep_1_id, rep_2_id, idt_id) from a complex rep_rel record, or None."""
    subs = rep_rel_rec.args
    rr = subs.get("REPRESENTATION_RELATIONSHIP")
    rrt = subs.get("REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION")
    if not rr or not rrt:
        return None
    # REPRESENTATION_RELATIONSHIP(name, desc, rep_1, rep_2) — complex sub-args are
    # 0-indexed (no leading '' name slot is stripped here; name/desc are present).
    refs = [v for v in rr if isinstance(v, _Ref)]
    if len(refs) < 2:
        return None
    rep_1, rep_2 = refs[0].id, refs[1].id
    idt = rrt[0] if rrt and isinstance(rrt[0], _Ref) else None
    if idt is None:
        return None
    return rep_1, rep_2, idt.id


def _build_product_name_map(pool_get, sdr_ids):
    """rep id -> product name, via SHAPE_DEFINITION_REPRESENTATION -> PRODUCT_DEFINITION_SHAPE
    -> PRODUCT_DEFINITION -> FORMATION -> PRODUCT. Used to label assembly-tree group nodes;
    any unresolvable link just leaves the rep unnamed (caller falls back to ``asm_<rep>``)."""
    name_of_rep: dict[int, str] = {}
    for sid in sdr_ids:
        rec = pool_get(sid)
        if rec is None or len(rec.args) < 2:
            continue
        defn, rep = rec.args[0], rec.args[1]
        if not (isinstance(defn, _Ref) and isinstance(rep, _Ref)) or rep.id in name_of_rep:
            continue
        name = None
        try:
            pds = pool_get(defn.id)  # PRODUCT_DEFINITION_SHAPE(name, desc, #pd)
            pd = pool_get(pds.args[2].id) if pds and isinstance(pds.args[2], _Ref) else None
            pdf = pool_get(pd.args[2].id) if pd and isinstance(pd.args[2], _Ref) else None
            prod = pool_get(pdf.args[2].id) if pdf and isinstance(pdf.args[2], _Ref) else None
            if prod is not None:
                for cand in (prod.args[1], prod.args[0]):
                    if isinstance(cand, str) and cand.strip():
                        name = cand.strip()
                        break
        except Exception:  # noqa: BLE001 - naming is best-effort metadata
            name = None
        if name:
            name_of_rep[rep.id] = name
    return name_of_rep


def _report_unplaced(n: int) -> None:
    """Say that ``n`` MAPPED_ITEMs could not be followed to what they place, or to where."""
    from ada.fem.formats import conversion_report

    why = "what it places, or where, could not be read"
    logger.warning("pure-Python STEP reader left out %d MAPPED_ITEM: %s", n, why)
    if conversion_report.is_collecting():
        conversion_report.current().omitted("python step reader", "MAPPED_ITEM", "", why, count=n)


def _is_shape_rep(kind: str) -> bool:
    """Whether an entity type is a shape representation, which has solids, surfaces or placements for items."""
    return kind.endswith("SHAPE_REPRESENTATION") and kind != "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION"


def _items_of(rec) -> list[int]:
    """The ids of the items of a representation record."""
    items = rec.args[1] if rec is not None and isinstance(rec.args, list) and len(rec.args) > 1 else None
    return [it.id for it in items if isinstance(it, _Ref)] if isinstance(items, (list, tuple)) else []


def _products_in_use(pool_get, nauo_ids) -> set[int]:
    """The product definitions that are a part of an assembly."""
    used = set()
    for nid in nauo_ids:
        rec = pool_get(nid)  # NEXT_ASSEMBLY_USAGE_OCCURRENCE(id, name, desc, #assembly, #part, ...)
        refs = [v.id for v in rec.args if isinstance(v, _Ref)] if rec is not None else []
        used.update(refs[1:2])
    return used


def _reps_of_products(pool_get, sdr_ids) -> dict[int, int]:
    """rep id -> the definition of the product whose shape it is."""
    of = {}
    for sid in sdr_ids:
        rec = pool_get(sid)
        refs = [v.id for v in rec.args if isinstance(v, _Ref)] if rec is not None else []
        shape = pool_get(refs[0]) if len(refs) > 1 else None
        if shape is not None and shape.type == "PRODUCT_DEFINITION_SHAPE" and isinstance(shape.args[-1], _Ref):
            of.setdefault(refs[1], shape.args[-1].id)
    return of


def _build_transform_map(
    pool_get,
    root_ids,
    cdsr_ids,
    srr_ids,
    rep_ids,
    sdr_ids=(),
    global_scale=1.0,
    mapped_ids=(),
    nauo_ids=(),
    angles=None,
):
    """Map each root solid id -> (matrices, paths): one world 4x4 matrix per placed
    instance, plus the matching assembly path — a root-first tuple of
    ``(rep_id, product_name)`` levels — so the scene graph can group instances the way
    the STEP product tree does.

    ``global_scale`` is the file's global length scale to metres (what the GLB writer
    multiplies positions by). When a representation declares its OWN length unit that
    differs (mixed mm/cm/metre files), its geometry and placement translations are
    brought into the global unit frame here — the per-instance matrix's rotation block
    is multiplied by the solid's ``rep_scale/global_scale`` (uniform scale commutes
    with rotation, so this scales the local geometry), and each placement translation
    is scaled by the factor of the rep it was authored in. Without this, parts
    authored in a non-global unit are mis-sized (e.g. metre-context fasteners in an
    mm file shrink 1000x and tessellate to near-zero-area slivers).

    ``mapped_ids`` are the MAPPED_ITEMs of the file: each places the solids of another representation in the one it is
    an item of, so that its origin comes to lie on its target. The solids are then only there, unless the
    representation is also the shape of a product that ``nauo_ids`` use in no assembly.

    ``angles``, a dict, gets the radians per plane-angle unit of each solid whose representation declares one.

    Resilient: any unresolved entity simply leaves a solid with the identity ([None]
    handled by the caller); never raises.
    """
    import numpy as np

    _factor_cache: dict[int, float] = {}

    def _rep_factor(rep_id) -> float:
        if rep_id is None:
            return 1.0
        f = _factor_cache.get(rep_id)
        if f is None:
            s = _representation_length_scale(pool_get, rep_id)
            f = (s / global_scale) if (s is not None and abs(global_scale) > 1e-300) else 1.0
            _factor_cache[rep_id] = f
        return f

    # solid id -> geom_rep id (from each representation's item list). A B-rep representation goes before one of
    # another type that lists the solid too.
    geomrep_of_solid: dict[int, int] = {}
    more_reps: dict[int, list[int]] = {}  # solid id -> the other B-rep representations that list it
    root_set, mapped_set = set(root_ids), set(mapped_ids)
    uses: dict[int, list[int]] = {}  # rep id -> the MAPPED_ITEMs in it
    angle_of_context: dict[int | None, float | None] = {None: None}
    for aid in rep_ids:
        rec = pool_get(aid)
        ctx = _representation_context_id(rec) if angles is not None else None
        if ctx not in angle_of_context:
            angle_of_context[ctx] = _context_plane_angle_scale(pool_get, pool_get(ctx))
        for item in _items_of(rec):
            if item in root_set:
                before = geomrep_of_solid.get(item)
                if before is not None and mapped_set:
                    more_reps.setdefault(item, []).append(aid if rec.type != _BREP_REP else before)
                if before is None or rec.type == _BREP_REP:
                    geomrep_of_solid[item] = aid
                    if angle_of_context[ctx] is not None:
                        angles[item] = angle_of_context[ctx]
            elif item in mapped_set:
                uses.setdefault(aid, []).append(item)

    # geom_rep id -> the reps on the other side of a standalone SRR.
    linked_reps: dict[int, list[int]] = {}
    geom_reps = {*geomrep_of_solid.values(), *uses, *(rep for reps in more_reps.values() for rep in reps)}
    for sid in srr_ids:
        rec = pool_get(sid)
        if rec is None or len(rec.args) < 4:
            continue
        ra, rb = rec.args[2], rec.args[3]
        if not (isinstance(ra, _Ref) and isinstance(rb, _Ref)):
            continue
        for rep, other in ((ra.id, rb.id), (rb.id, ra.id)):
            if rep in geom_reps:
                linked_reps.setdefault(rep, []).append(other)

    # rep_1 id -> list of (rep_2 id, item_1 id, item_2 id) edges (from CDSR/rep_rel/IDT).
    edges: dict[int, list] = {}
    for cid in cdsr_ids:
        cdsr = pool_get(cid)
        if cdsr is None:
            continue
        rr_rec = _cdsr_rep_rel(pool_get, cdsr)
        if rr_rec is None:
            continue
        edge = _rep_rel_edge(pool_get, rr_rec)
        if edge is None:
            continue
        rep_1, rep_2, idt_id = edge
        idt = pool_get(idt_id)
        if idt is None or idt.type != "ITEM_DEFINED_TRANSFORMATION" or len(idt.args) < 4:
            continue
        i1, i2 = idt.args[2], idt.args[3]
        if not (isinstance(i1, _Ref) and isinstance(i2, _Ref)):
            continue
        edges.setdefault(rep_1, []).append((rep_2, i1.id, i2.id))

    name_of_rep = _build_product_name_map(pool_get, sdr_ids)

    def _place_rep(geom_rep: int) -> int:
        """The rep that stands for ``geom_rep`` in assemblies: a linked one, unless only ``geom_rep`` itself is placed
        or named, as where the solids and the surfaces of one part are in a rep each."""
        linked = linked_reps.get(geom_rep)
        if not linked:
            return geom_rep
        return next((rep for rep in (*linked, geom_rep) if rep in edges or rep in name_of_rep), linked[0])

    # rep id (as placed) -> list of (rep id it is mapped into, matrix), from the MAPPED_ITEMs
    mapped: dict[int, list] = {}
    unplaced = 0
    for user, items in uses.items():
        for item in items:
            rec = pool_get(item)  # MAPPED_ITEM(name, #representation_map, #target)
            source = pool_get(rec.args[1].id) if len(rec.args) > 2 and isinstance(rec.args[1], _Ref) else None
            target = rec.args[2] if source is not None else None
            onto = pool_get(target.id) if isinstance(target, _Ref) else None
            if source is None or source.type != "REPRESENTATION_MAP" or onto is None:
                unplaced += 1
                continue
            origin, rep = source.args[0], source.args[1]
            t = _placement_matrix(pool_get, target.id) if onto.type == "AXIS2_PLACEMENT_3D" else None
            t = _operator_matrix(pool_get, onto) if t is None else t
            if t is None or not isinstance(rep, _Ref):
                unplaced += 1
                continue
            t[:3, 3] *= _rep_factor(user)
            if isinstance(origin, _Ref):
                m_origin = _placement_matrix(pool_get, origin.id)
                m_origin[:3, 3] *= _rep_factor(rep.id)
                t = t @ np.linalg.inv(m_origin)
            mapped.setdefault(_place_rep(rep.id), []).append((_place_rep(user), t))
    if unplaced:
        _report_unplaced(unplaced)

    stands_alone: set[int] = set()  # of the mapped reps, those that are the shape of a product in no assembly
    if mapped:
        in_use = _products_in_use(pool_get, nauo_ids)
        for rep, definition in _reps_of_products(pool_get, sdr_ids).items():
            if definition not in in_use:
                stands_alone.add(_place_rep(rep))

    def _path_level(rep_id: int) -> tuple:
        return (rep_id, name_of_rep.get(rep_id) or f"asm_{rep_id}")

    def _world_matrices(rep_id: int, _seen: frozenset) -> list:
        """All ``(matrix, path)`` pairs reaching ``rep_id`` (a rep that is rep_1 of
        edges); path is root-first. Each edge T_edge maps this rep's coords -> its
        parent rep; recurse to root."""
        out_edges = edges.get(rep_id, ())
        maps = mapped.get(rep_id, ())
        if not out_edges and not maps:
            return [(np.eye(4), (_path_level(rep_id),))]  # root rep: its coords ARE world
        if rep_id in _seen:
            return [(np.eye(4), (_path_level(rep_id),))]  # cycle guard
        seen2 = _seen | {rep_id}
        mats: list = []
        for rep_2, i1, i2 in out_edges:
            m_child = _placement_matrix(pool_get, i1)
            m_parent = _placement_matrix(pool_get, i2)
            # Placement points are authored in their own rep's unit; bring each
            # translation into the global unit frame before composing so a
            # mixed-unit child/parent pair maps consistently.
            m_child[:3, 3] *= _rep_factor(rep_id)
            m_parent[:3, 3] *= _rep_factor(rep_2)
            try:
                t_edge = np.linalg.inv(m_child) @ m_parent
            except np.linalg.LinAlgError:
                t_edge = np.eye(4)
            for t_parent, parent_path in _world_matrices(rep_2, seen2):
                mats.append((t_parent @ t_edge, parent_path + (_path_level(rep_id),)))
        if maps and not out_edges and rep_id in stands_alone:
            mats.append((np.eye(4), (_path_level(rep_id),)))
        linked = _Places(m for m, _ in mats) if maps and out_edges else ()
        for user, t_map in maps:
            for t_parent, parent_path in _world_matrices(user, seen2):
                t = t_parent @ t_map
                # A file may state one use of a part both ways, as a link in the assembly and as a mapped item.
                if t not in linked:
                    mats.append((t, parent_path + (_path_level(rep_id),)))
        return mats

    tmap: dict[int, tuple] = {}
    for sid in root_ids:
        geom_rep = geomrep_of_solid.get(sid)
        # Flat/baked file: the item of no representation -> identity, yield once.
        if geom_rep is None:
            continue
        # The placement rep is the SRR's other side; when there's no standalone SRR
        # (box_comp-style: the geom rep itself is rep_1 of the CDSR edge) fall back to the
        # geom rep so its outgoing edges are found directly.
        place_rep = _place_rep(geom_rep)
        try:
            pairs = _world_matrices(place_rep, frozenset())
        except Exception:  # noqa: BLE001 - never crash a read over a placement chain
            pairs = [(np.eye(4), None)]
        # The solid may be in a representation that stands on its own and in one that is placed by mapped items.
        found = None
        for rep in more_reps.get(sid, ()):
            other = _place_rep(rep)
            if other != place_rep and (other in mapped or place_rep in mapped):
                found = found or _Places(m for m, _ in pairs)
                more = [(m, p) for m, p in _world_matrices(other, frozenset()) if m not in found]
                pairs += more
                for m, _ in more:
                    found.add(m)
        mats = [m for m, _p in pairs]
        # Bake the solid's own length-unit factor into each instance's rotation block
        # (uniform scale commutes with rotation), scaling its local geometry into the
        # global unit frame. An identity-placement solid in a non-global unit thus
        # gains a pure-scale transform, so mixed-unit parts come out the right size
        # rather than collapsing to near-zero-area slivers.
        factor = _rep_factor(geom_rep)
        if abs(factor - 1.0) > 1e-12:
            for m in mats:
                m[:3, :3] *= factor
        # Drop pure-identity lists to a no-op (single instance, transform=None).
        nontrivial = [m for m in mats if not np.allclose(m, np.eye(4), atol=1e-12)]
        if not nontrivial and len(mats) <= 1:
            continue
        tmap[sid] = (mats, [p for _m, p in pairs])
    # solid id -> owning product name. The PRODUCT may be linked (via its SDR) to
    # either the solid's geom rep (flat files) or, when the solid is placed
    # through a SHAPE_REPRESENTATION_RELATIONSHIP, to the placement rep — so try the
    # placement rep first, then the geom rep. Independent of any transform chain, so
    # both flat and deeply-placed solids get the real part name.
    name_of_solid = {}
    for sid in root_ids:
        gr = geomrep_of_solid.get(sid)
        if gr is None:
            continue
        place = _place_rep(gr)
        nm = name_of_rep.get(place) or name_of_rep.get(gr)
        if nm:
            name_of_solid[sid] = nm
    return tmap, name_of_solid


# SI prefix -> factor relative to the unprefixed unit (we only resolve METRE).
_SI_PREFIX_SCALE = {
    "KILO": 1e3,
    "DECI": 1e-1,
    "CENTI": 1e-2,
    "MILLI": 1e-3,
    "MICRO": 1e-6,
    "NANO": 1e-9,
}
# CONVERSION_BASED_UNIT names -> metres. The exact factor lives in a referenced
# MEASURE_WITH_UNIT record; resolving it cross-statement isn't worth it when the
# unit *name* already pins the factor exactly. Some writers (e.g. Abaqus) express
# even plain millimetres this way rather than via an SI prefix.
_CONV_UNIT_SCALE = {
    "MILLIMETRE": 1e-3,
    "MILLIMETER": 1e-3,
    "MM": 1e-3,
    "CENTIMETRE": 1e-2,
    "CENTIMETER": 1e-2,
    "CM": 1e-2,
    "METRE": 1.0,
    "METER": 1.0,
    "M": 1.0,
    "INCH": 0.0254,
    "INCHES": 0.0254,
    "IN": 0.0254,
    "FOOT": 0.3048,
    "FEET": 0.3048,
    "FT": 0.3048,
    "YARD": 0.9144,
    "MILE": 1609.344,
}

#: The representation of B-reps. The surfaces, meshes and primitives of a file are in others.
_BREP_REP = "ADVANCED_BREP_SHAPE_REPRESENTATION"

# Chunk size of the ``os.pread`` scan for the unit records. Module-level so tests can shrink it
# to exercise records straddling a chunk boundary.
_UNIT_SCAN_CHUNK = 1 << 20  # 1 MiB


def detect_step_length_unit_scale(filepath) -> float:
    """Factor converting the file's global length unit to METRES (e.g. 0.001 for a
    millimetre file, 0.0254 for inch). 1.0 when the file is in metres or declares no unit.

    The global unit is the one the geometry is expressed in: the length unit in the
    ``GLOBAL_UNIT_ASSIGNED_CONTEXT`` of the lowest-id representation (``_UNIT_REP_TYPES``)
    whose context declares one -- not merely the first unit record in the file (an inch file
    also carries the SI millimetre its conversion factor is based on, often at a lower id).
    Without a representation context, the lowest-id length unit that is not just the base of a
    conversion-based unit wins. A ``CONVERSION_BASED_UNIT`` resolves to its
    ``LENGTH_MEASURE_WITH_UNIT`` value times the scale of the referenced unit (recursively, so
    foot -> inch -> millimetre works), its name only as a fallback. Mirrors adacpp's
    ``StepReader::detect_unit_scale``: the placements and scales its reader gives are in this unit, so
    another choice here would make a file with several units a wrong size as a whole.

    glTF mandates metres, so the streaming GLB path multiplies positions by this; the OCC
    reader does the same conversion internally via ``xstep.cascade.unit``.

    One bounded-memory scan: chunked ``os.pread`` + C-level regex over statement heads (the
    unit records routinely sit at the very END of a multi-GB DATA section, so a whole-file
    mmap would fault it all into RSS). Only the unit / context / measure records are parsed;
    the representations are read back by offset, lowest id first, until one resolves."""
    return _global_length_unit(filepath)[0]


def step_length_unit_is_conversion_based(filepath) -> bool:
    """True when the file's global length unit (see :func:`detect_step_length_unit_scale`) is
    a ``CONVERSION_BASED_UNIT`` (inch, foot, or a named millimetre defined through a
    ``LENGTH_MEASURE_WITH_UNIT``) rather than a plain ``SI_UNIT``."""
    return _global_length_unit(filepath)[1]


#: The representations whose context may give the unit of a file, as adacpp's reader has them.
_UNIT_REP_TYPES = (
    "ADVANCED_BREP_SHAPE_REPRESENTATION",
    "SHAPE_REPRESENTATION",
    "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
    "FACETED_BREP_SHAPE_REPRESENTATION",
    "GEOMETRICALLY_BOUNDED_SURFACE_SHAPE_REPRESENTATION",
)
_UNIT_SIMPLE_TYPES = (
    *_UNIT_REP_TYPES,
    "GLOBAL_UNIT_ASSIGNED_CONTEXT",
    "CONVERSION_BASED_UNIT",
    "LENGTH_MEASURE_WITH_UNIT",
    "MEASURE_WITH_UNIT",
    "SI_UNIT",
)
# a simple record of one of the types above, or the first sub-record name of a complex one
_UNIT_HEAD_RE = re.compile(
    rb"#(\d+)[ \t\r\n]*=[ \t\r\n]*(?:("
    + b"|".join(t.encode("ascii") for t in _UNIT_SIMPLE_TYPES)
    + rb")[ \t\r\n]*\(|\([ \t\r\n]*([A-Z_0-9]+))"
)


# A whole-file scan per call is ~1 s per 100 MB; a STEP read asks several times (import units,
# the transform map, the GLB writer), so results are memoised per file identity + mtime + size.
_GLOBAL_UNIT_CACHE: dict[tuple, tuple[float, bool]] = {}
_GLOBAL_UNIT_CACHE_MAX = 64


def _global_length_unit(filepath) -> tuple[float, bool]:
    """``(metres per global length unit, unit is conversion-based)``; ``(1.0, False)`` when the
    file declares no length unit or can't be read."""
    import os

    try:
        st = os.stat(filepath)
        key = (os.path.realpath(filepath), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except OSError:
        return 1.0, False
    hit = _GLOBAL_UNIT_CACHE.get(key)
    if hit is None:
        hit = _scan_global_length_unit(filepath)
        if len(_GLOBAL_UNIT_CACHE) >= _GLOBAL_UNIT_CACHE_MAX:
            _GLOBAL_UNIT_CACHE.clear()
        _GLOBAL_UNIT_CACHE[key] = hit
    return hit


def _scan_global_length_unit(filepath) -> tuple[float, bool]:
    import os

    try:
        fd = os.open(str(filepath), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        return 1.0, False
    try:
        size = os.fstat(fd).st_size
        recs: dict[int, _Rec] = {}
        reps: list[tuple[int, int]] = []  # (id, offset) of each of _UNIT_REP_TYPES
        for m, off in _iter_chunk_matches(fd, size, _UNIT_HEAD_RE, chunk=_UNIT_SCAN_CHUNK):
            rid = int(m.group(1))
            simple = m.group(2)
            if simple is not None and simple.endswith(b"SHAPE_REPRESENTATION"):
                reps.append((rid, off))
                continue
            # complex records: every sub-record of a unit / measure-with-unit is a *_UNIT type,
            # every sub-record of a representation context a *_CONTEXT type
            if simple is None and not m.group(3).endswith((b"_UNIT", b"_CONTEXT")):
                continue
            parsed = _parse_statement(_read_statement_pread(fd, off, size))
            if parsed is not None and parsed[0] == rid:
                recs[rid] = _Rec(parsed[1], parsed[2])

        rep_recs: dict[int, _Rec] = {}

        def pool_get(rid):
            rec = recs.get(rid)
            return rec if rec is not None else rep_recs.get(rid)

        seen_ctx: set[int] = set()
        for rid, off in sorted(reps):
            parsed = _parse_statement(_read_statement_pread(fd, off, size))
            if parsed is None or parsed[0] != rid:
                continue
            rec = _Rec(parsed[1], parsed[2])
            ctx_id = _representation_context_id(rec)
            if ctx_id is None or ctx_id in seen_ctx:
                continue
            seen_ctx.add(ctx_id)
            hit = _context_length_unit(pool_get, pool_get(ctx_id))
            if hit is not None:
                unit_id, scale = hit
                return scale, _is_conversion_based_unit(pool_get(unit_id))
    except (OSError, ValueError):
        return 1.0, False
    finally:
        os.close(fd)

    # No representation context resolved: pick among the unit records, skipping units that
    # are only the base of a conversion-based unit's measure (the inch file's SI millimetre).
    bases: set[int] = set()
    for rec in recs.values():
        cbu = _cbu_args(rec)
        for v in cbu or ():
            if isinstance(v, _Ref):
                mwu = _measure_with_unit(recs.get(v.id))
                if mwu is not None and mwu[1] is not None:
                    bases.add(mwu[1])
    best = base_best = None
    for rid in sorted(recs):
        s = _unit_length_scale(recs.get, rid)
        if s is None:
            continue
        if rid in bases:
            base_best = base_best or (s, _is_conversion_based_unit(recs[rid]))
        elif best is None:
            best = (s, _is_conversion_based_unit(recs[rid]))
    if best is not None:
        return best
    if base_best is not None:
        return base_best
    if any(r.type == _COMPLEX and isinstance(r.args, dict) and "LENGTH_UNIT" in r.args for r in recs.values()):
        logger.warning("detect_step_length_unit_scale: %s: unrecognised LENGTH_UNIT -- assuming metres", filepath)
    return 1.0, False


def _si_unit_length_scale(args) -> float | None:
    """Length scale to metres of an ``SI_UNIT`` arg list -- ``(prefix, .METRE.)`` as in the
    complex sub-record, ``(*, prefix, .METRE.)`` as a simple instance, or a bare
    ``(.METRE.)`` -- or None."""
    if not args:
        return None
    if _enum_name(args[-1]).strip(".").upper() not in ("METRE", "METER"):
        return None
    prefix = args[-2] if len(args) >= 2 else None  # ``SI_UNIT(.METRE.)`` occurs too
    if not isinstance(prefix, _Enum):  # ``$`` (no prefix) -> base metre
        return 1.0
    return _SI_PREFIX_SCALE.get(prefix.name.strip("."), 1.0)


def _cbu_args(rec):
    """The ``CONVERSION_BASED_UNIT(name, conversion_factor)`` args of a unit record, or None."""
    if rec is None:
        return None
    if rec.type == _COMPLEX and isinstance(rec.args, dict):
        return rec.args.get("CONVERSION_BASED_UNIT")
    return rec.args if rec.type == "CONVERSION_BASED_UNIT" else None


def _is_conversion_based_unit(rec) -> bool:
    return _cbu_args(rec) is not None


def _measure_with_unit(rec, kind: str = "LENGTH_MEASURE_WITH_UNIT"):
    """``(value, unit id | None)`` of a ``MEASURE_WITH_UNIT`` or its subtype ``kind``, a length (simple, or the
    complex ``( LENGTH_MEASURE_WITH_UNIT() MEASURE_WITH_UNIT(v, #u) )``), or None."""
    if rec is None:
        return None
    if rec.type == _COMPLEX and isinstance(rec.args, dict):
        if kind not in rec.args:
            return None
        args = rec.args.get("MEASURE_WITH_UNIT")
    elif rec.type in (kind, "MEASURE_WITH_UNIT"):
        args = rec.args
    else:
        return None
    value = unit = None
    for v in args or ():
        if value is None and isinstance(v, (int, float)) and not isinstance(v, bool):
            value = float(v)
        elif value is None and isinstance(v, (list, tuple)) and v and isinstance(v[0], (int, float)):
            value = float(v[0])
        elif isinstance(v, _Ref):
            unit = v.id
    return None if value is None else (value, unit)


def _unit_length_scale(pool_get, unit_id: int, _depth: int = 0) -> float | None:
    """Metres per one unit of entity ``unit_id``, or None if it isn't a length unit.

    Handles a plain ``SI_UNIT``, the complex ``( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(...) )``
    (sub-records in any order) and ``CONVERSION_BASED_UNIT`` -- resolved as its
    ``LENGTH_MEASURE_WITH_UNIT`` value times the scale of the referenced unit, recursively (the
    base may itself be conversion-based), with the unit's name as the fallback. Mirrors
    adacpp's ``StepReader::length_unit_scale``."""
    if _depth > 8:  # a malformed self-referencing unit chain
        return None
    rec = pool_get(unit_id)
    if rec is None:
        return None
    if rec.type == _COMPLEX and isinstance(rec.args, dict):
        si = rec.args.get("SI_UNIT")
        if si is not None:
            s = _si_unit_length_scale(si)
            if s is not None:
                return s
        if rec.args.get("LENGTH_UNIT") is not None and rec.args.get("CONVERSION_BASED_UNIT") is not None:
            return _conversion_based_length_scale(pool_get, rec.args["CONVERSION_BASED_UNIT"], _depth)
        return None
    if rec.type == "SI_UNIT":
        return _si_unit_length_scale(rec.args)
    if rec.type == "CONVERSION_BASED_UNIT":
        return _conversion_based_length_scale(pool_get, rec.args, _depth)
    return None


def _conversion_based_length_scale(pool_get, cbu_args, depth: int) -> float | None:
    name = next((v for v in cbu_args if isinstance(v, str)), "")
    for v in cbu_args:
        if not isinstance(v, _Ref):
            continue
        mwu = _measure_with_unit(pool_get(v.id))
        if mwu is None or not mwu[0] > 0 or mwu[1] is None:
            continue
        base = _unit_length_scale(pool_get, mwu[1], depth + 1)
        if base is not None:
            return mwu[0] * base
    return _CONV_UNIT_SCALE.get(name.strip().upper())


def _representation_context_id(rec) -> int | None:
    """The context of a representation record: its last ``_Ref`` arg (after the items)."""
    if rec is None or not isinstance(rec.args, list):
        return None
    for v in reversed(rec.args):
        if isinstance(v, _Ref):
            return v.id
    return None


def _context_length_unit(pool_get, ctx) -> tuple[int, float] | None:
    """``(unit id, metres per unit)`` of the length unit a (possibly complex) context's
    ``GLOBAL_UNIT_ASSIGNED_CONTEXT`` assigns, or None."""
    if ctx is None:
        return None
    units = None
    if ctx.type == _COMPLEX and isinstance(ctx.args, dict):
        gua = ctx.args.get("GLOBAL_UNIT_ASSIGNED_CONTEXT")
        if gua and isinstance(gua[0], (list, tuple)):
            units = gua[0]
    elif ctx.type == "GLOBAL_UNIT_ASSIGNED_CONTEXT" and ctx.args and isinstance(ctx.args[0], (list, tuple)):
        units = ctx.args[0]
    for u in units or ():
        if isinstance(u, _Ref):
            s = _unit_length_scale(pool_get, u.id)
            if s is not None:
                return u.id, s
    return None


def _representation_length_scale(pool_get, rep_id: int) -> float | None:
    """Length-unit scale (to metres) of a SHAPE_REPRESENTATION's own context, via its
    ``GLOBAL_UNIT_ASSIGNED_CONTEXT`` unit list. None when the rep carries no length
    unit. Some CAD systems mix mm/cm/metre contexts in one file, so geometry must be
    scaled per representation rather than by a single global unit."""
    ctx_id = _representation_context_id(pool_get(rep_id))
    if ctx_id is None:
        return None
    hit = _context_length_unit(pool_get, pool_get(ctx_id))
    return None if hit is None else hit[1]


# Radians per named plane-angle unit — the fallback when a CONVERSION_BASED_UNIT names its
# angle unit but its MEASURE_WITH_UNIT factor can't be resolved (the factor is normally read
# straight off the referenced PLANE_ANGLE_MEASURE_WITH_UNIT record, which is exact).
_PLANE_ANGLE_NAME_SCALE = {
    "DEGREE": math.pi / 180.0,
    "DEGREES": math.pi / 180.0,
    "ARC_DEGREE": math.pi / 180.0,
    "RADIAN": 1.0,
    "RADIANS": 1.0,
    "GRAD": math.pi / 200.0,
    "GRADIAN": math.pi / 200.0,
    "GON": math.pi / 200.0,
}


def _unit_plane_angle_scale(pool_get, unit_id: int) -> float | None:
    """Radians-per-unit of a plane-angle unit entity, or None if it isn't one.

    STEP tags every plane angle (notably ``CONICAL_SURFACE.semi_angle``) in the unit the
    owning ``GLOBAL_UNIT_ASSIGNED_CONTEXT`` declares. ``ada.geom`` (and both the OCC and
    adacpp kernels) want radians, so a file whose context is ``CONVERSION_BASED_UNIT('DEGREE')``
    must have its angles multiplied by ``pi/180``. The plain SI form is the radian (factor 1).
    """
    rec = pool_get(unit_id)
    if rec is None:
        return None
    if rec.type == _COMPLEX and isinstance(rec.args, dict):
        if "PLANE_ANGLE_UNIT" not in rec.args:
            return None
        if rec.args.get("SI_UNIT") is not None:  # SI_UNIT($, .RADIAN.) — the base radian
            return 1.0
        cbu = rec.args.get("CONVERSION_BASED_UNIT")
        if cbu:
            for v in cbu:  # exact factor from the referenced PLANE_ANGLE_MEASURE_WITH_UNIT
                if isinstance(v, _Ref):
                    measure = _measure_with_unit(pool_get(v.id), "PLANE_ANGLE_MEASURE_WITH_UNIT")
                    if measure is not None and measure[0] > 0:
                        return measure[0]
            if isinstance(cbu[0], str):  # fall back to the unit name
                return _PLANE_ANGLE_NAME_SCALE.get(cbu[0].strip().upper())
        return None
    if rec.type == "SI_UNIT":  # bare SI_UNIT($, .RADIAN.)
        if rec.args and _enum_name(rec.args[-1]).strip(".").upper() == "RADIAN":
            return 1.0
    return None


def _context_plane_angle_scale(pool_get, ctx_rec) -> float | None:
    """Radians-per-unit of the plane-angle unit assigned by a (possibly complex) context
    record's ``GLOBAL_UNIT_ASSIGNED_CONTEXT`` unit list, or None."""
    if ctx_rec is None:
        return None
    units = None
    if ctx_rec.type == _COMPLEX and isinstance(ctx_rec.args, dict):
        gua = ctx_rec.args.get("GLOBAL_UNIT_ASSIGNED_CONTEXT")
        if gua and isinstance(gua[0], (list, tuple)):
            units = gua[0]
    elif ctx_rec.type == "GLOBAL_UNIT_ASSIGNED_CONTEXT" and ctx_rec.args and isinstance(ctx_rec.args[0], (list, tuple)):
        units = ctx_rec.args[0]
    if not units:
        return None
    for u in units:
        if isinstance(u, _Ref):
            s = _unit_plane_angle_scale(pool_get, u.id)
            if s is not None:
                return s
    return None


def _representation_plane_angle_scale(pool_get, rep_id: int) -> float | None:
    """Radians-per-unit of the plane-angle unit of a representation's own context (its
    trailing context ``_Ref``), mirroring :func:`_representation_length_scale`."""
    rec = pool_get(rep_id)
    if rec is None or not isinstance(rec.args, list):
        return None
    for v in reversed(rec.args):  # the context is the last _Ref arg (after the items list)
        if isinstance(v, _Ref):
            return _context_plane_angle_scale(pool_get, pool_get(v.id))
    return None


def _detect_plane_angle_scale(pool_get, rep_ids=(), all_recs=None) -> float:
    """The file's radians-per-unit plane-angle factor (1.0 radian, ~0.01745 degree).

    Resolved from a representation's context first (works for the lazy offset pool, which
    can't be enumerated), then — dict pool only — by scanning every record for any
    ``GLOBAL_UNIT_ASSIGNED_CONTEXT``. Defaults to 1.0 (radians) when undetectable, so files
    that omit the unit (or the adapy emitter's own SI output) are unchanged."""
    for rid in rep_ids:
        s = _representation_plane_angle_scale(pool_get, rid)
        if s is not None:
            return s
    if all_recs is not None:
        for rec in all_recs:
            s = _context_plane_angle_scale(pool_get, rec)
            if s is not None:
                return s
    return 1.0


_HEADER_RE = re.compile(r"^\s*#(\d+)\s*=\s*([A-Z0-9_]+)\s*\(", re.S)
_COMPLEX_RE = re.compile(r"^\s*#(\d+)\s*=\s*\(", re.S)  # #id=(NAME(..)NAME(..)..) complex record
_COMPLEX = "__COMPLEX__"


def _iter_statements(fh, chunk_size: int = 1 << 20) -> Iterator[str]:
    """Yield raw Part-21 statements (text between ``;`` separators), streaming.

    ``;`` inside a quoted string does not terminate a statement. STEP strings
    are single-quoted with ``''`` as an escaped quote; the simple in/out toggle
    handles both because there is never a ``;`` between the two quote chars of
    an escaped pair.
    """
    pending = ""
    in_str = False
    while True:
        chunk = fh.read(chunk_size)
        if not chunk:
            break
        start = 0
        for j, c in enumerate(chunk):
            if c == "'":
                in_str = not in_str
            elif c == ";" and not in_str:
                yield pending + chunk[start:j]
                pending = ""
                start = j + 1
        pending += chunk[start:]
    if pending.strip():
        yield pending


def _parse_seq(s: str, i: int, end_char: str) -> tuple[list, int]:
    """Parse a comma-separated value sequence starting at ``i`` until ``end_char``."""
    vals: list = []
    n = len(s)
    while i < n:
        while i < n and s[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        c = s[i]
        if c == end_char:
            return vals, i + 1
        if c == ",":
            i += 1
            continue
        val, i = _parse_value(s, i)
        vals.append(val)
    return vals, i


def _parse_value(s: str, i: int) -> tuple[object, int]:
    c = s[i]
    if c == "(":
        return _parse_seq(s, i + 1, ")")
    if c == "'":
        j = s.find("'", i + 1)
        while j >= 0 and s.startswith("'", j + 1):  # escaped quote
            j = s.find("'", j + 2)
        j = len(s) if j < 0 else j
        text = s[i + 1 : j]
        if text and ("\\" in text or "'" in text or "\n" in text or "\r" in text):
            text = step_text(text)
        return text, j + 1
    if c == "#":
        j = i + 1
        while j < len(s) and s[j].isdigit():
            j += 1
        return _Ref(int(s[i + 1 : j])), j
    if c == ".":
        j = i + 1
        while j < len(s) and s[j] != ".":
            j += 1
        return _Enum(s[i + 1 : j]), j + 1
    if c == "*":
        return _STAR, i + 1
    if c == "$":
        return _DOLLAR, i + 1
    # bare token: number, keyword, or a typed parameter
    j = i
    while j < len(s) and s[j] not in ",()":
        j += 1
    tok = s[i:j].strip()
    if j < len(s) and s[j] == "(" and tok and (tok[0].isalpha() or tok[0] == "_"):
        # A STEP typed parameter — a select value that carries its own type name:
        # PARAMETER_VALUE(0.), LENGTH_MEASURE(1.5), POSITIVE_LENGTH_MEASURE(2.).
        # Without this the token stops at '(' and the type NAME leaks out as the
        # value ('PARAMETER_VALUE'), with the payload trailing as a separate list —
        # so a TRIMMED_CURVE's trim reads as a string and float() raises. The name is
        # redundant (the holding entity already fixes the meaning), so unwrap to the
        # payload; every measure type is single-valued and collapses to its scalar.
        inner, k = _parse_seq(s, j + 1, ")")
        return (inner[0] if len(inner) == 1 else inner), k
    return _parse_scalar(tok), j


def _parse_scalar(tok: str):
    try:
        return int(tok)
    except ValueError:
        pass
    try:
        return float(tok)
    except ValueError:
        return tok


# --------------------------------------------------------------------------- #
# Entity resolution: parsed tokens -> adapy geom objects
# --------------------------------------------------------------------------- #
@dataclass
class _Rec:
    type: str
    args: list


class _Resolver:
    """Resolves instance ids into adapy geom objects against an entity pool,
    memoizing within a single solid so shared points/edges are built once."""

    def __init__(self, pool: dict[int, _Rec], angle_scale: float = 1.0):
        self._pool = pool
        self._cache: dict[int, object] = {}
        # Radians per file plane-angle unit — applied to plane angles the file tags in its
        # declared angle unit (e.g. CONICAL_SURFACE.semi_angle in a DEGREE context). 1.0 for
        # a radian context (the default), ~0.01745 for degrees.
        self.angle_scale = angle_scale

    def reset_cache(self):
        self._cache = {}

    def deref(self, val):
        """Resolve a value that may be a reference into a built object."""
        if isinstance(val, _Ref):
            return self.resolve(val.id)
        return val

    def resolve(self, ref_id: int):
        cached = self._cache.get(ref_id, _STAR)
        if cached is not _STAR:
            return cached
        rec = self._pool.get(ref_id)
        if rec is None:
            raise KeyError(f"unresolved reference #{ref_id}")
        obj = self._build(rec)
        self._cache[ref_id] = obj
        return obj

    def _build(self, rec: _Rec):
        if rec.type == _COMPLEX:
            return _build_complex(self, rec.args)  # rec.args is a {SUBTYPE: subargs} dict
        builder = _BUILDERS.get(rec.type) or _ROOT_BUILDERS.get(rec.type)  # the latter: a B-rep as an operand
        if builder is None:
            raise StepStreamUnsupported(f"entity type {rec.type} not supported by the streaming reader")
        return builder(self, rec.args)


def _enum_true(v) -> bool:
    return isinstance(v, _Enum) and v.name == "T"


def _b_cartesian_point(r: _Resolver, a: list) -> Point:
    coords = a[1]  # ('', (x, y, z))
    return Point(*[float(x) for x in coords])


def _b_direction(r: _Resolver, a: list) -> Direction:
    coords = a[1]
    return Direction(*[float(x) for x in coords])


def _b_vector(r: _Resolver, a: list) -> Direction:
    # VECTOR('', #orientation, magnitude) -> the (unit) direction; magnitude is
    # irrelevant for the consumers here (Line.dir is a Direction).
    return r.deref(a[1])


def _b_vertex_point(r: _Resolver, a: list) -> Point:
    return r.deref(a[1])  # VERTEX_POINT('', #point)


def _b_axis2_placement_3d(r: _Resolver, a: list) -> Axis2Placement3D:
    # AXIS2_PLACEMENT_3D('', #location, #axis, #ref_direction)
    location = r.deref(a[1])
    kwargs = {"location": location}
    if len(a) > 2 and isinstance(a[2], _Ref):
        kwargs["axis"] = r.deref(a[2])
    if len(a) > 3 and isinstance(a[3], _Ref):
        kwargs["ref_direction"] = r.deref(a[3])
    return Axis2Placement3D(**kwargs)


def _b_line(r: _Resolver, a: list) -> Line:
    return Line(pnt=r.deref(a[1]), dir=r.deref(a[2]))


def _b_circle(r: _Resolver, a: list) -> Circle:
    return Circle(position=r.deref(a[1]), radius=float(a[2]))


def _b_ellipse(r: _Resolver, a: list) -> Ellipse:
    # ELLIPSE('', #position, semi_axis_1, semi_axis_2)
    return Ellipse(position=r.deref(a[1]), semi_axis1=float(a[2]), semi_axis2=float(a[3]))


def _b_parabola(r: _Resolver, a: list) -> Parabola:
    # PARABOLA('', #position, focal_dist)
    return Parabola(position=r.deref(a[1]), focal_dist=float(a[2]))


def _b_hyperbola(r: _Resolver, a: list) -> Hyperbola:
    # HYPERBOLA('', #position, semi_axis, semi_imag_axis)
    return Hyperbola(position=r.deref(a[1]), semi_axis=float(a[2]), semi_imag_axis=float(a[3]))


def _b_polyline(r: _Resolver, a: list) -> PolyLine:
    # POLYLINE('', (#points))
    return PolyLine(points=[r.deref(p) for p in a[1]])


def _trim_value(r: _Resolver, item):
    """One trimming-select of a TRIMMED_CURVE: either a CARTESIAN_POINT ref (-> Point)
    or a PARAMETER_VALUE (-> float). The parser hands typed reals through as floats."""
    if isinstance(item, _Ref):
        return r.deref(item)
    try:
        return float(item)
    except (TypeError, ValueError):
        return r.deref(item)


def _b_trimmed_curve(r: _Resolver, a: list) -> TrimmedCurve:
    # TRIMMED_CURVE('', #basis_curve, (trim_1), (trim_2), sense_agreement, master_repr)
    basis = r.deref(a[1])
    t1 = _trim_value(r, a[2][0] if a[2] else 0.0)
    t2 = _trim_value(r, a[3][0] if a[3] else 1.0)
    # A PARAMETER_VALUE trim on a conic basis (circle / ellipse) is an angle in the file's
    # plane-angle unit, so a DEGREE-context arc trimmed at "90" means 90 deg, not 90 rad. Scale
    # numeric trims to radians (the serializer's arc sampler treats them as radians). Line and
    # b-spline bases parameterize by length / knot value — the angle unit must not touch those,
    # and CARTESIAN_POINT trims (Point objects) carry no unit here.
    angle_scale = getattr(r, "angle_scale", 1.0)
    if angle_scale != 1.0 and isinstance(basis, (Circle, Ellipse)):
        if isinstance(t1, float):
            t1 *= angle_scale
        if isinstance(t2, float):
            t2 *= angle_scale
    return TrimmedCurve(
        basis_curve=basis,
        trim1=t1,
        trim2=t2,
        sense_agreement=_enum_true(a[4]),
        master_representation=_enum_name(a[5]) if len(a) > 5 else "PARAMETER",
    )


def _b_composite_curve_segment(r: _Resolver, a: list) -> CompositeCurveSegment:
    # COMPOSITE_CURVE_SEGMENT(transition, same_sense, #parent_curve)
    return CompositeCurveSegment(parent_curve=r.deref(a[2]), same_sense=_enum_true(a[1]), transition=_enum_name(a[0]))


def _b_composite_curve(r: _Resolver, a: list) -> CompositeCurve:
    # COMPOSITE_CURVE('', (#segments), self_intersect)
    return CompositeCurve(segments=[r.deref(s) for s in a[1]])


def _b_pcurve(r: _Resolver, a: list) -> PCurve:
    # PCURVE('', #basis_surface, #reference_to_curve) — the 2D curve lives in a
    # DEFINITIONAL_REPRESENTATION; keep the basis surface and the (best-effort) ref so
    # the p-curve imports natively. Tessellation uses the 3D edge curve, not this.
    try:
        ref = r.deref(a[2])
    except Exception:  # noqa: BLE001 - representation wrapper not modelled; keep surface
        ref = None
    return PCurve(basis_surface=r.deref(a[1]), reference_curve=ref)


def _b_surface_curve(r: _Resolver, a: list):
    # SURFACE_CURVE / SEAM_CURVE('', #curve_3d, (#associated_geometry...), master)
    # The first arg is the 3D curve (LINE/CIRCLE/ELLIPSE/B-spline) — the edge geometry
    # we need; the associated p-curves only trim it on the face and aren't required to
    # build/tessellate via the backend. Unwrapping keeps OCCT-written STEP (any flavor)
    # readable without falling back to the kernel reader.
    return r.deref(a[1])


def _b_edge_curve(r: _Resolver, a: list) -> EdgeCurve:
    # EDGE_CURVE('', #start_vertex, #end_vertex, #edge_geometry, same_sense)
    start = r.deref(a[1])
    end = r.deref(a[2])
    geometry = r.deref(a[3])
    return EdgeCurve(start=start, end=end, edge_geometry=geometry, same_sense=_enum_true(a[4]))


def _b_oriented_edge(r: _Resolver, a: list) -> OrientedEdge:
    # ORIENTED_EDGE('', *, *, #edge_element, orientation)
    edge_element = r.deref(a[3])
    orientation = _enum_true(a[4])
    start, end = edge_element.start, edge_element.end
    if not orientation:
        start, end = end, start
    return OrientedEdge(start=start, end=end, edge_element=edge_element, orientation=orientation)


def _b_edge_loop(r: _Resolver, a: list) -> EdgeLoop:
    return EdgeLoop(edge_list=[r.deref(x) for x in a[1]])


class _DegenerateLoop:
    """A VERTEX_LOOP — a single-vertex 'loop' at a pole/apex of a closed surface
    (sphere/cone). Not a real boundary wire; dropped from a face's bounds."""

    __slots__ = ()


_DEGENERATE_LOOP = _DegenerateLoop()


def _b_vertex_loop(r: _Resolver, a: list) -> _DegenerateLoop:
    return _DEGENERATE_LOOP


def _b_face_bound(r: _Resolver, a: list) -> FaceBound:
    # FACE_BOUND / FACE_OUTER_BOUND('', #bound, orientation)
    return FaceBound(bound=r.deref(a[1]), orientation=_enum_true(a[2]))


def _b_plane(r: _Resolver, a: list) -> Plane:
    return Plane(position=r.deref(a[1]))


def _b_cylindrical_surface(r: _Resolver, a: list) -> CylindricalSurface:
    return CylindricalSurface(position=r.deref(a[1]), radius=float(a[2]))


def _b_conical_surface(r: _Resolver, a: list) -> ConicalSurface:
    # CONICAL_SURFACE('', #position, radius, semi_angle). semi_angle is a plane angle in the
    # file's declared angle unit — scale it to the radians ada.geom/adacpp expect. Without this
    # a DEGREE-context cone (e.g. semi_angle 1.5 -> read as 1.5 rad ~= 86 deg) becomes a
    # near-degenerate flat cone that libtess2 meshes to zero triangles, dropping the face.
    return ConicalSurface(
        position=r.deref(a[1]), radius=float(a[2]), semi_angle=float(a[3]) * getattr(r, "angle_scale", 1.0)
    )


def _b_spherical_surface(r: _Resolver, a: list) -> SphericalSurface:
    # SPHERICAL_SURFACE('', #position, radius). A complete sphere face is closed in
    # both u and v, so OCCT bounds it with a single degenerate VERTEX_LOOP (no edges) —
    # which the reader filters out, leaving an empty-bounds AdvancedFace. The OCC face
    # builder makes the natural full sphere from the surface in that case.
    return SphericalSurface(position=r.deref(a[1]), radius=float(a[2]))


def _b_toroidal_surface(r: _Resolver, a: list) -> ToroidalSurface:
    # TOROIDAL_SURFACE('', #position, major_radius, minor_radius)
    return ToroidalSurface(position=r.deref(a[1]), major_radius=float(a[2]), minor_radius=float(a[3]))


def _b_axis1_placement(r: _Resolver, a: list) -> Axis1Placement:
    # AXIS1_PLACEMENT('', #location, #axis)
    axis = r.deref(a[2]) if len(a) > 2 and isinstance(a[2], _Ref) else Direction(0.0, 0.0, 1.0)
    return Axis1Placement(location=r.deref(a[1]), axis=axis)


def _b_surface_of_revolution(r: _Resolver, a: list) -> SurfaceOfRevolution:
    # SURFACE_OF_REVOLUTION('', #swept_curve, #axis_position(AXIS1_PLACEMENT))
    return SurfaceOfRevolution(swept_curve=r.deref(a[1]), axis_position=r.deref(a[2]))


def _b_surface_of_linear_extrusion(r: _Resolver, a: list) -> SurfaceOfLinearExtrusion:
    # SURFACE_OF_LINEAR_EXTRUSION('', #swept_curve, #extrusion_axis(VECTOR))
    vec_rec = r._pool.get(a[2].id) if isinstance(a[2], _Ref) else None
    direction = r.deref(a[2])  # _b_vector returns the (unit) Direction
    depth = 1.0
    if vec_rec is not None and vec_rec.type == "VECTOR":
        try:
            depth = float(vec_rec.args[2])  # VECTOR('', #orientation, magnitude)
        except (IndexError, TypeError, ValueError):
            depth = 1.0
    return SurfaceOfLinearExtrusion(
        swept_curve=r.deref(a[1]), position=None, extrusion_direction=direction, depth=depth
    )


def _b_rectangular_trimmed_surface(r: _Resolver, a: list) -> RectangularTrimmedSurface:
    # RECTANGULAR_TRIMMED_SURFACE('', #basis, u1, u2, v1, v2, usense, vsense)
    return RectangularTrimmedSurface(
        basis_surface=r.deref(a[1]),
        u1=float(a[2]),
        u2=float(a[3]),
        v1=float(a[4]),
        v2=float(a[5]),
        usense=_enum_true(a[6]),
        vsense=_enum_true(a[7]),
    )


def _b_curve_bounded_surface(r: _Resolver, a: list):
    # CURVE_BOUNDED_SURFACE('', #basis_surface, (#boundaries), implicit_outer). Modelled
    # as CurveBoundedPlane when the basis is a Plane (the common case); otherwise keep
    # the basis surface so the region still imports + tessellates from its bounds.
    basis = r.deref(a[1])
    bounds = [r.deref(b) for b in a[2]] if len(a) > 2 and a[2] else []
    if isinstance(basis, Plane) and bounds:
        return CurveBoundedPlane(basis_surface=basis, outer_boundary=bounds[0], inner_boundaries=bounds[1:])
    return basis


def _b_offset_surface(r: _Resolver, a: list) -> OffsetSurface:
    # OFFSET_SURFACE('', #basis_surface, distance, self_intersect)
    return OffsetSurface(basis_surface=r.deref(a[1]), distance=float(a[2]), self_intersect=_enum_true(a[3]))


# -- placements / point-on / replicas / offsets ----------------------------- #
def _b_axis2_placement_2d(r: _Resolver, a: list) -> Axis2Placement3D:
    # AXIS2_PLACEMENT_2D('', #location, #ref_direction) — promote to a 3D placement.
    kwargs = {"location": r.deref(a[1])}
    if len(a) > 2 and isinstance(a[2], _Ref):
        kwargs["ref_direction"] = r.deref(a[2])
    return Axis2Placement3D(**kwargs)


def _b_point_on_curve(r: _Resolver, a: list) -> PointOnCurve:
    # POINT_ON_CURVE('', #basis_curve, parameter)
    return PointOnCurve(basis_curve=r.deref(a[1]), parameter=float(a[2]))


def _b_point_on_surface(r: _Resolver, a: list) -> PointOnSurface:
    # POINT_ON_SURFACE('', #basis_surface, u, v)
    return PointOnSurface(basis_surface=r.deref(a[1]), u=float(a[2]), v=float(a[3]))


def _b_offset_curve_3d(r: _Resolver, a: list) -> OffsetCurve3D:
    # OFFSET_CURVE_3D('', #basis_curve, distance, self_intersect, #ref_direction)
    ref = r.deref(a[4]) if len(a) > 4 and isinstance(a[4], _Ref) else None
    return OffsetCurve3D(
        basis_curve=r.deref(a[1]), distance=float(a[2]), self_intersect=_enum_true(a[3]), ref_direction=ref
    )


def _b_replica(r: _Resolver, a: list):
    # CURVE_REPLICA / SURFACE_REPLICA('', #parent, #transformation): import the parent
    # geom natively (the rigid transform is recorded upstream, not applied here).
    return r.deref(a[1])


def _b_surface_patch(r: _Resolver, a: list):
    # SURFACE_PATCH('', #parent_surface, u_transition, v_transition, u_sense, v_sense)
    return r.deref(a[1])


def _b_rectangular_composite_surface(r: _Resolver, a: list) -> RectangularCompositeSurface:
    # RECTANGULAR_COMPOSITE_SURFACE('', ((#surface_patch, ...), ...))
    grid = []
    for row in a[1]:
        for patch in row:
            p = r.deref(patch)
            grid.append(getattr(p, "parent_surface", p))
    return RectangularCompositeSurface(segments=grid)


# -- solids / models -------------------------------------------------------- #
def _as_axis2(p):
    """Coerce an Axis1Placement (location + axis, no ref dir) into Axis2Placement3D so
    CSG-primitive geom (which expects a full placement) imports + builds."""
    if isinstance(p, Axis1Placement):
        return Axis2Placement3D(location=p.location, axis=p.axis)
    return p


def _b_faceted_brep(r: _Resolver, a: list) -> FacetedBrep:
    # FACETED_BREP('', #outer_closed_shell)  (planar-faced manifold solid)
    return FacetedBrep(outer=r.deref(a[1]))


def _b_block(r: _Resolver, a: list) -> Box:
    # BLOCK('', #position, x, y, z)
    return Box(position=_as_axis2(r.deref(a[1])), x_length=float(a[2]), y_length=float(a[3]), z_length=float(a[4]))


def _b_right_circular_cylinder(r: _Resolver, a: list) -> Cylinder:
    # RIGHT_CIRCULAR_CYLINDER('', #position, height, radius)
    return Cylinder(position=_as_axis2(r.deref(a[1])), radius=float(a[3]), height=float(a[2]))


def _b_right_circular_cone(r: _Resolver, a: list) -> Cone:
    # RIGHT_CIRCULAR_CONE('', #position, height, radius, semi_angle)
    return Cone(position=_as_axis2(r.deref(a[1])), bottom_radius=float(a[3]), height=float(a[2]))


def _b_sphere(r: _Resolver, a: list) -> Sphere:
    # SPHERE('', radius, #centre)
    return Sphere(center=r.deref(a[2]), radius=float(a[1]))


def _b_torus(r: _Resolver, a: list) -> Torus:
    # TORUS('', #position, major_radius, minor_radius)
    return Torus(position=r.deref(a[1]), major_radius=float(a[2]), minor_radius=float(a[3]))


def _b_arbitrary_closed_profile_def(r: _Resolver, a: list) -> ArbitraryProfileDef:
    # ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#outer_curve) — the profile form the adacpp
    # native STEP writer (stream_ngeom_to_step / stream_step_to_step) emits for rigid
    # EXTRUDED_AREA_SOLIDs; the Python ap242 writer only ever emitted baked B-reps, so the
    # reader never needed it before.
    from ada.geom.surfaces import ProfileType

    return ArbitraryProfileDef(profile_type=ProfileType.from_str(_enum_name(a[0])), outer_curve=r.deref(a[2]))


def _b_extruded_area_solid(r: _Resolver, a: list) -> ExtrudedAreaSolid:
    # EXTRUDED_AREA_SOLID('', #swept_area, #position, #extruded_direction, depth)
    return ExtrudedAreaSolid(
        swept_area=r.deref(a[1]), position=r.deref(a[2]), extruded_direction=r.deref(a[3]), depth=float(a[4])
    )


def _b_revolved_area_solid(r: _Resolver, a: list) -> RevolvedAreaSolid:
    # REVOLVED_AREA_SOLID('', #swept_area, #axis(AXIS1_PLACEMENT), angle)
    return RevolvedAreaSolid(
        swept_area=r.deref(a[1]), position=None, axis=r.deref(a[2]), angle=float(a[3]) * getattr(r, "angle_scale", 1.0)
    )


def _b_boolean_result(r: _Resolver, a: list) -> BooleanResult:
    # BOOLEAN_RESULT('', operator, #first_operand, #second_operand); without the name inside a complex record
    operator, first, second = a[-3:]
    return BooleanResult(
        operator=BoolOpEnum.from_str(_enum_name(operator)), first_operand=r.deref(first), second_operand=r.deref(second)
    )


def _operand_ids(etype: str, args) -> list[int]:
    """The solids a boolean, or the CSG_SOLID around a tree, is made of: parts of that root, not roots themselves."""
    if etype not in ("BOOLEAN_RESULT", "CSG_SOLID") or not isinstance(args, list):
        return []
    return [a.id for a in args if isinstance(a, _Ref)]


def _b_csg_solid(r: _Resolver, a: list):
    # CSG_SOLID('', #tree_root_expression) — unwrap to its boolean tree / primitive.
    return r.deref(a[1])


def _b_geometric_set(r: _Resolver, a: list) -> GeometricCurveSet:
    # GEOMETRIC_SET / GEOMETRIC_CURVE_SET('', (#elements)) — loose points/curves/surfaces.
    return GeometricCurveSet(elements=[r.deref(x) for x in a[1]])


# -- AP242 tessellated geometry --------------------------------------------- #
def _b_coordinates_list(r: _Resolver, a: list):
    # COORDINATES_LIST('', npoints, ((x,y,z), ...)) — an inline point table.
    pts = a[2] if len(a) > 2 and isinstance(a[2], (list, tuple)) else a[-1]
    return [Point(*[float(c) for c in p]) for p in pts]


def _b_triangulated_face_set(r: _Resolver, a: list) -> TriangulatedFaceSet:
    # *_TRIANGULATED_FACE_SET / TRIANGULATED_SURFACE_SET: coordinates first; the rest
    # carry triangle index triples (ints, kept 1-based to match the IFC convention) and
    # optional per-vertex normals (reals). Argument order varies by exporter, so classify.
    coords = []
    first = r.deref(a[1]) if isinstance(a[1], _Ref) else None
    if isinstance(first, list) and first and isinstance(first[0], Point):
        coords = first
    normals: list = []
    tris: list = []
    for arg in a[2:]:
        if isinstance(arg, (list, tuple)) and arg and isinstance(arg[0], (list, tuple)) and len(arg[0]) == 3:
            if all(isinstance(x, int) for x in arg[0]):
                tris = arg
            elif all(isinstance(x, (int, float)) for x in arg[0]):
                normals = [Direction(*[float(c) for c in n]) for n in arg]
    indices = [int(i) for tri in tris for i in tri]  # flattened, 1-based
    return TriangulatedFaceSet(coordinates=coords, normals=normals, indices=indices)


def _b_tessellated_shell(r: _Resolver, a: list):
    # TESSELLATED_SHELL / TESSELLATED_SOLID('', (#items), ...) — wraps tessellated face
    # set(s). Return the single item; merge coords+indices (offsetting) for several.
    items = [r.deref(x) for x in a[1]] if isinstance(a[1], (list, tuple)) else [r.deref(a[1])]
    items = [it for it in items if isinstance(it, TriangulatedFaceSet)]
    if len(items) == 1:
        return items[0]
    coords: list = []
    indices: list = []
    normals: list = []
    for it in items:
        off = len(coords)
        coords.extend(it.coordinates)
        normals.extend(it.normals)
        indices.extend(i + off for i in it.indices)  # indices are 1-based; offset by prior count
    return TriangulatedFaceSet(coordinates=coords, normals=normals, indices=indices)


def _b_manifold_surface_shape_rep(r: _Resolver, a: list):
    # MANIFOLD_SURFACE_SHAPE_REPRESENTATION('', (#items), #context): a shape rep whose
    # items are shells / surface models. Return the single item directly, else wrap the
    # shells' faces in one OpenShell so the representation imports + renders.
    items = [r.deref(x) for x in a[1]]
    if len(items) == 1:
        return items[0]
    faces = []
    for it in items:
        faces.extend(getattr(it, "cfs_faces", None) or getattr(it, "sbsm_boundary", None) or [])
    return OpenShell(cfs_faces=faces) if faces else (items[0] if items else None)


def _b_advanced_face(r: _Resolver, a: list) -> AdvancedFace:
    # ADVANCED_FACE('', (#bounds), #face_surface, same_sense)
    # Drop degenerate vertex-loop bounds (pole/apex of a closed surface) — they
    # carry no boundary wire; the surface trims to its real edge-loop bounds.
    bounds = [fb for fb in (r.deref(x) for x in a[1]) if not isinstance(fb.bound, _DegenerateLoop)]
    return AdvancedFace(bounds=bounds, face_surface=r.deref(a[2]), same_sense=_enum_true(a[3]))


def _b_closed_shell(r: _Resolver, a: list) -> ClosedShell:
    return ClosedShell(cfs_faces=[r.deref(x) for x in a[1]])


def _b_open_shell(r: _Resolver, a: list) -> OpenShell:
    # OPEN_SHELL('', (#faces)) — a pure (thickness-less) surface shell.
    return OpenShell(cfs_faces=[r.deref(x) for x in a[1]])


def _b_poly_loop(r: _Resolver, a: list) -> PolyLoop:
    # POLY_LOOP('', (#points)) — a faceted-brep polygon boundary.
    return PolyLoop(polygon=[r.deref(p) for p in a[1]])


def _b_connected_face_set(r: _Resolver, a: list) -> OpenShell:
    # CONNECTED_FACE_SET('', (#faces)) — the supertype of CLOSED/OPEN_SHELL. Import as an
    # OpenShell so it both maps to a native shell type and tessellates from its faces.
    return OpenShell(cfs_faces=[r.deref(x) for x in a[1]])


def _b_subface(r: _Resolver, a: list):
    # SUBFACE('', (#bounds), #parent_face): a region of a parent face. The sub-region has
    # no own surface — reuse the parent's geometry with the sub-bounds so it imports +
    # builds (rare; over-covers only if the sub-bounds are ignored).
    parent = r.deref(a[2])
    bounds = [fb for fb in (r.deref(x) for x in a[1]) if not isinstance(fb.bound, _DegenerateLoop)]
    fs = getattr(parent, "face_surface", None)
    if fs is not None:
        return AdvancedFace(bounds=bounds or parent.bounds, face_surface=fs, same_sense=True)
    return parent


def _b_subedge(r: _Resolver, a: list):
    # SUBEDGE('', #start, #end, #parent_edge): a segment of a parent edge. Reuse the
    # parent's 3D curve with the sub start/end vertices.
    parent = r.deref(a[3])
    geom = getattr(parent, "edge_geometry", parent)
    return EdgeCurve(start=r.deref(a[1]), end=r.deref(a[2]), edge_geometry=geom, same_sense=True)


def _b_shell_based_surface_model(r: _Resolver, a: list) -> ShellBasedSurfaceModel:
    # SHELL_BASED_SURFACE_MODEL('', (#shells)) — how a surface (no-thickness) shape
    # is wrapped, e.g. a curved B-spline plate exported as an open shell.
    return ShellBasedSurfaceModel(sbsm_boundary=[r.deref(x) for x in a[1]])


# -- B-splines -------------------------------------------------------------- #
def _enum_name(v) -> str:
    return v.name if isinstance(v, _Enum) else str(v)


def _make_bspline_curve(r, degree, cp_refs, curve_form, closed, si, mults, knots, knot_spec, weights=None):
    cps = [r.deref(ref) for ref in cp_refs]
    common = dict(
        degree=int(degree),
        control_points_list=cps,
        curve_form=BSplineCurveFormEnum(_enum_name(curve_form)),
        closed_curve=_enum_true(closed),
        self_intersect=_enum_true(si),
        knot_multiplicities=[int(x) for x in mults],
        knots=[float(x) for x in knots],
        knot_spec=KnotType.from_str(_enum_name(knot_spec)),
    )
    if weights is not None:
        return RationalBSplineCurveWithKnots(**common, weights_data=[float(w) for w in weights])
    return BSplineCurveWithKnots(**common)


def _make_bspline_surface(
    r,
    u_deg,
    v_deg,
    cp_grid,
    surf_form,
    u_closed,
    v_closed,
    si,
    u_mults,
    v_mults,
    u_knots,
    v_knots,
    knot_spec,
    weights=None,
):
    cps = [[r.deref(ref) for ref in row] for row in cp_grid]
    common = dict(
        u_degree=int(u_deg),
        v_degree=int(v_deg),
        control_points_list=cps,
        surface_form=BSplineSurfaceForm.from_str(_enum_name(surf_form)),
        u_closed=_enum_true(u_closed),
        v_closed=_enum_true(v_closed),
        self_intersect=_enum_true(si),
        u_multiplicities=[int(x) for x in u_mults],
        v_multiplicities=[int(x) for x in v_mults],
        u_knots=[float(x) for x in u_knots],
        v_knots=[float(x) for x in v_knots],
        knot_spec=KnotType.from_str(_enum_name(knot_spec)),
    )
    if weights is not None:
        # Rational B-spline surface: carry the weight grid into the native geom. The OCC
        # backend builds a rational Geom_BSplineSurface from it and trims the face from
        # the 3D boundary wire (OCC computes the p-curves), so these solids tessellate
        # natively instead of being skipped. (Earlier this raised on the theory that
        # 3D->UV reprojection collapses the face; in practice OCC's MakeFace handles the
        # rational surface from the 3D wire — verified building all faces of the skipped
        # solids. Authored 2D p-curves, when a file supplies them, still take the
        # SURFACE_CURVE/pcurve path and override this.)
        return RationalBSplineSurfaceWithKnots(**common, weights_data=[[float(w) for w in row] for row in weights])
    return BSplineSurfaceWithKnots(**common)


def _b_bspline_curve_with_knots(r: _Resolver, a: list):
    # B_SPLINE_CURVE_WITH_KNOTS('', degree, (cps), form, .closed., .si., (mults), (knots), spec)
    return _make_bspline_curve(r, a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8])


def _b_bspline_surface_with_knots(r: _Resolver, a: list):
    # B_SPLINE_SURFACE_WITH_KNOTS('', u_deg, v_deg, (cp grid), form, .uc., .vc., .si.,
    #                             (u_mults), (v_mults), (u_knots), (v_knots), spec)
    return _make_bspline_surface(r, a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8], a[9], a[10], a[11], a[12])


def _implicit_bspline_knots(knot_type: str, degree: int, n_cps: int):
    """Knots + multiplicities for a B-spline subtype that omits explicit knots
    (BEZIER / UNIFORM / QUASI_UNIFORM), derived from degree + control-point count as
    ``default_b_spline_knots`` and ``default_b_spline_knot_mult`` of ISO 10303-42 do. Lets
    these map onto the existing (Rational)BSplineCurve/Surface geom. ``ValueError`` when no
    such knots exist for the degree and the count."""
    d = int(degree)
    n = int(n_cps)
    if d < 1 or n < d + 1:
        raise ValueError(f"degree {d} with {n} control points")
    if knot_type == "PIECEWISE_BEZIER_KNOTS":
        segs, rest = divmod(n - 1, d)  # neighbouring segments share a control point
        if rest:
            raise ValueError(f"degree {d} with {n} control points, which is no whole number of Bezier segments")
        knots = [float(i) for i in range(segs + 1)]
        mults = [d + 1] + [d] * (segs - 1) + [d + 1]
    elif knot_type == "QUASI_UNIFORM_KNOTS":
        n_interior = n - d - 1  # clamped ends, uniform mult-1 interior
        knots = [float(i) for i in range(n_interior + 2)]
        mults = [d + 1] + [1] * n_interior + [d + 1]
    else:  # UNIFORM_KNOTS — every knot mult 1, from -degree, so that the curve itself starts at 0
        n_knots = n + d + 1
        knots = [float(i - d) for i in range(n_knots)]
        mults = [1] * n_knots
    return knots, mults


# The subtypes with implied knots, by their name without _CURVE / _SURFACE.
_IMPLIED_KNOT_TYPES = {
    "BEZIER": "PIECEWISE_BEZIER_KNOTS",
    "UNIFORM": "UNIFORM_KNOTS",
    "QUASI_UNIFORM": "QUASI_UNIFORM_KNOTS",
}


def _implied_knots(entity: str, *directions):
    """``(knot type, [(knots, mults), ...])`` of an entity such as ``UNIFORM_SURFACE``, for each
    ``(degree, control-point count)`` in ``directions``."""
    knot_type = _IMPLIED_KNOT_TYPES[entity.rpartition("_")[0]]
    try:
        return knot_type, [_implicit_bspline_knots(knot_type, d, n) for d, n in directions]
    except ValueError as ex:
        raise StepStreamUnsupported(f"{entity} not supported by the streaming reader: {ex}") from ex


def _implied_knots_curve(r: _Resolver, entity: str, c: list, weights=None):
    # c: B_SPLINE_CURVE's own args, [degree, cps, form, closed, si]
    spec, [(k, m)] = _implied_knots(entity, (c[0], len(c[1])))
    return _make_bspline_curve(r, *c[:5], m, k, spec, weights)


def _implied_knots_surface(r: _Resolver, entity: str, s: list, weights=None):
    # s: B_SPLINE_SURFACE's own args, [u_deg, v_deg, cp_grid, form, u_closed, v_closed, si]
    n_v = len(s[2][0]) if s[2] else 0
    spec, [(uk, um), (vk, vm)] = _implied_knots(entity, (s[0], len(s[2])), (s[1], n_v))
    return _make_bspline_surface(r, *s[:7], um, vm, uk, vk, spec, weights)


# As simple instances they inherit the supertype's args, behind the leading name.
def _b_bezier_curve(r: _Resolver, a: list):
    return _implied_knots_curve(r, "BEZIER_CURVE", a[1:])


def _b_uniform_curve(r: _Resolver, a: list):
    return _implied_knots_curve(r, "UNIFORM_CURVE", a[1:])


def _b_quasi_uniform_curve(r: _Resolver, a: list):
    return _implied_knots_curve(r, "QUASI_UNIFORM_CURVE", a[1:])


def _b_bezier_surface(r: _Resolver, a: list):
    return _implied_knots_surface(r, "BEZIER_SURFACE", a[1:])


def _b_uniform_surface(r: _Resolver, a: list):
    return _implied_knots_surface(r, "UNIFORM_SURFACE", a[1:])


def _b_quasi_uniform_surface(r: _Resolver, a: list):
    return _implied_knots_surface(r, "QUASI_UNIFORM_SURFACE", a[1:])


def _build_complex(r: _Resolver, subs: dict):
    """Build a rational/non-rational B-spline from a complex record's sub-entities, its knots
    explicit (``.._WITH_KNOTS``) or implied by the subtype (BEZIER / UNIFORM / QUASI_UNIFORM).
    Note: complex sub-entity args have NO leading '' name, so they are 0-indexed."""
    if "B_SPLINE_SURFACE" in subs:
        s = subs["B_SPLINE_SURFACE"]  # [u_deg, v_deg, cp_grid, form, u_closed, v_closed, si]
        rat = subs.get("RATIONAL_B_SPLINE_SURFACE")  # [weight_grid] or None
        weights = rat[0] if rat else None
        if "B_SPLINE_SURFACE_WITH_KNOTS" in subs:
            k = subs["B_SPLINE_SURFACE_WITH_KNOTS"]  # [u_mults, v_mults, u_knots, v_knots, spec]
            return _make_bspline_surface(r, *s[:7], *k[:5], weights)
        for kind in _IMPLIED_KNOT_TYPES:
            if f"{kind}_SURFACE" in subs:
                return _implied_knots_surface(r, f"{kind}_SURFACE", s, weights)
    if "B_SPLINE_CURVE" in subs:
        c = subs["B_SPLINE_CURVE"]  # [degree, cps, form, closed, si]
        rat = subs.get("RATIONAL_B_SPLINE_CURVE")  # [weights] or None
        weights = rat[0] if rat else None
        if "B_SPLINE_CURVE_WITH_KNOTS" in subs:
            k = subs["B_SPLINE_CURVE_WITH_KNOTS"]  # [mults, knots, spec]
            return _make_bspline_curve(r, *c[:5], *k[:3], weights)
        for kind in _IMPLIED_KNOT_TYPES:
            if f"{kind}_CURVE" in subs:
                return _implied_knots_curve(r, f"{kind}_CURVE", c, weights)
    raise StepStreamUnsupported(f"complex entity {sorted(subs)} not supported by the streaming reader")


_BUILDERS = {
    "CARTESIAN_POINT": _b_cartesian_point,
    "DIRECTION": _b_direction,
    "VECTOR": _b_vector,
    "VERTEX_POINT": _b_vertex_point,
    "AXIS2_PLACEMENT_3D": _b_axis2_placement_3d,
    "AXIS2_PLACEMENT_2D": _b_axis2_placement_2d,
    "POINT_ON_CURVE": _b_point_on_curve,
    "POINT_ON_SURFACE": _b_point_on_surface,
    "OFFSET_CURVE_3D": _b_offset_curve_3d,
    "INTERSECTION_CURVE": _b_surface_curve,
    "CURVE_REPLICA": _b_replica,
    "SURFACE_REPLICA": _b_replica,
    "SURFACE_PATCH": _b_surface_patch,
    "RECTANGULAR_COMPOSITE_SURFACE": _b_rectangular_composite_surface,
    "LINE": _b_line,
    "CIRCLE": _b_circle,
    "ELLIPSE": _b_ellipse,
    "PARABOLA": _b_parabola,
    "HYPERBOLA": _b_hyperbola,
    "POLYLINE": _b_polyline,
    "TRIMMED_CURVE": _b_trimmed_curve,
    "COMPOSITE_CURVE": _b_composite_curve,
    "COMPOSITE_CURVE_SEGMENT": _b_composite_curve_segment,
    "PCURVE": _b_pcurve,
    "B_SPLINE_CURVE_WITH_KNOTS": _b_bspline_curve_with_knots,
    "B_SPLINE_SURFACE_WITH_KNOTS": _b_bspline_surface_with_knots,
    "BEZIER_CURVE": _b_bezier_curve,
    "UNIFORM_CURVE": _b_uniform_curve,
    "QUASI_UNIFORM_CURVE": _b_quasi_uniform_curve,
    "BEZIER_SURFACE": _b_bezier_surface,
    "UNIFORM_SURFACE": _b_uniform_surface,
    "QUASI_UNIFORM_SURFACE": _b_quasi_uniform_surface,
    "SURFACE_CURVE": _b_surface_curve,
    "SEAM_CURVE": _b_surface_curve,
    "EDGE_CURVE": _b_edge_curve,
    "ORIENTED_EDGE": _b_oriented_edge,
    "EDGE_LOOP": _b_edge_loop,
    "VERTEX_LOOP": _b_vertex_loop,
    "FACE_BOUND": _b_face_bound,
    "FACE_OUTER_BOUND": _b_face_bound,
    "AXIS1_PLACEMENT": _b_axis1_placement,
    "PLANE": _b_plane,
    "CYLINDRICAL_SURFACE": _b_cylindrical_surface,
    "CONICAL_SURFACE": _b_conical_surface,
    "SPHERICAL_SURFACE": _b_spherical_surface,
    "TOROIDAL_SURFACE": _b_toroidal_surface,
    "SURFACE_OF_REVOLUTION": _b_surface_of_revolution,
    "SURFACE_OF_LINEAR_EXTRUSION": _b_surface_of_linear_extrusion,
    "RECTANGULAR_TRIMMED_SURFACE": _b_rectangular_trimmed_surface,
    "CURVE_BOUNDED_SURFACE": _b_curve_bounded_surface,
    "OFFSET_SURFACE": _b_offset_surface,
    "ADVANCED_FACE": _b_advanced_face,
    "FACE_SURFACE": _b_advanced_face,
    "SUBFACE": _b_subface,
    "SUBEDGE": _b_subedge,
    "POLY_LOOP": _b_poly_loop,
    "CONNECTED_FACE_SET": _b_connected_face_set,
    "CLOSED_SHELL": _b_closed_shell,
    "OPEN_SHELL": _b_open_shell,
    # ORIENTED_CLOSED_SHELL('', *, #base_closed_shell, orientation): a CLOSED_SHELL reused
    # with an orientation flag (e.g. the void shells of a BREP_WITH_VOIDS). The supertype's
    # cfs_faces field (arg 1) is DERIVED in the oriented subtype -> emitted as ``*`` (the
    # _STAR sentinel); the real base shell is arg 2, the orientation arg 3. Resolve arg 2 —
    # dereffing arg 1 yields the bare ``*`` sentinel (0 faces), which silently dropped every
    # void shell. The orientation only flips face normals, which tessellation treats as
    # double-sided. No geometry left behind.
    "ORIENTED_CLOSED_SHELL": lambda r, a: r.deref(a[2]),
    "SHELL_BASED_SURFACE_MODEL": _b_shell_based_surface_model,
    # solids / models
    "FACETED_BREP": _b_faceted_brep,
    "BLOCK": _b_block,
    "RIGHT_CIRCULAR_CYLINDER": _b_right_circular_cylinder,
    "RIGHT_CIRCULAR_CONE": _b_right_circular_cone,
    "SPHERE": _b_sphere,
    "TORUS": _b_torus,
    "ARBITRARY_CLOSED_PROFILE_DEF": _b_arbitrary_closed_profile_def,
    "EXTRUDED_AREA_SOLID": _b_extruded_area_solid,
    "REVOLVED_AREA_SOLID": _b_revolved_area_solid,
    "BOOLEAN_RESULT": _b_boolean_result,
    "CSG_SOLID": _b_csg_solid,
    "GEOMETRIC_CURVE_SET": _b_geometric_set,
    "GEOMETRIC_SET": _b_geometric_set,
    "MANIFOLD_SURFACE_SHAPE_REPRESENTATION": _b_manifold_surface_shape_rep,
    # AP242 tessellated geometry
    "COORDINATES_LIST": _b_coordinates_list,
    "TRIANGULATED_FACE_SET": _b_triangulated_face_set,
    "TRIANGULATED_SURFACE_SET": _b_triangulated_face_set,
    "COMPLEX_TRIANGULATED_FACE_SET": _b_triangulated_face_set,
    "TESSELLATED_SHELL": _b_tessellated_shell,
    "TESSELLATED_SOLID": _b_tessellated_shell,
}


# Top-level renderable geometry roots — one yielded Geometry per record. A solid
def _b_brep_with_voids(r: _Resolver, a: list) -> ClosedShell:
    """BREP_WITH_VOIDS('name', outer_shell, (void_shells)) — a solid with internal cavities.

    The void shells (arg 2, each an ORIENTED_CLOSED_SHELL -> CLOSED_SHELL) are the cavity
    boundaries. They are invisible from outside, but step2glb (the parity reference)
    tessellates every ADVANCED_FACE including the voids, so we render them too: drop them and
    the face count falls short of the file's (e.g. 2450 faces across 38 voided solids in one
    assembly). Each void face keeps its own ``same_sense`` (cavity normals point inward, as in
    the file) — we do not reorient, matching step2glb's straight per-face tessellation.
    """
    outer = r.deref(a[1])
    voids = a[2] if len(a) > 2 else None
    outer_faces = getattr(outer, "cfs_faces", None)
    if not voids or outer_faces is None:
        return outer
    merged = list(outer_faces)
    for v in voids:
        shell = r.deref(v)
        v_faces = getattr(shell, "cfs_faces", None)
        if v_faces:
            merged.extend(v_faces)
    return ClosedShell(cfs_faces=merged)


# (MANIFOLD_SOLID_BREP -> its ClosedShell), a solid with internal cavities
# (BREP_WITH_VOIDS -> outer shell + void shells, all faces, for step2glb parity), and a pure
# surface shell (SHELL_BASED_SURFACE_MODEL -> ShellBasedSurfaceModel). Shells nested inside
# these are reached by reference, never yielded on their own, so no double-count. Without the
# BREP_WITH_VOIDS entry these solids were silently dropped (38 of them in one CAD assembly).
_ROOT_BUILDERS = {
    "MANIFOLD_SOLID_BREP": lambda r, a: r.deref(a[1]),
    "BREP_WITH_VOIDS": _b_brep_with_voids,
    "SHELL_BASED_SURFACE_MODEL": _b_shell_based_surface_model,
    # additional renderable roots (CSG primitives, swept + faceted solids, boolean trees)
    "FACETED_BREP": _b_faceted_brep,
    "BLOCK": _b_block,
    "RIGHT_CIRCULAR_CYLINDER": _b_right_circular_cylinder,
    "RIGHT_CIRCULAR_CONE": _b_right_circular_cone,
    "SPHERE": _b_sphere,
    "TORUS": _b_torus,
    "EXTRUDED_AREA_SOLID": _b_extruded_area_solid,
    "REVOLVED_AREA_SOLID": _b_revolved_area_solid,
    # The solids these two refer to are not roots of their own (_operand_ids).
    "BOOLEAN_RESULT": _b_boolean_result,
    "CSG_SOLID": _b_csg_solid,
    "TRIANGULATED_FACE_SET": _b_triangulated_face_set,
    "TRIANGULATED_SURFACE_SET": _b_triangulated_face_set,
    "COMPLEX_TRIANGULATED_FACE_SET": _b_triangulated_face_set,
    "TESSELLATED_SHELL": _b_tessellated_shell,
    "TESSELLATED_SOLID": _b_tessellated_shell,
    # Wireframe bodies (GEOMETRICALLY_BOUNDED_WIREFRAME_SHAPE_REPRESENTATION
    # items): loose curves are renderable line geometry — without these entries
    # a wire-only STEP (e.g. adapy's own GEOMETRIC_CURVE_SET export of a
    # sectionless SAT wire body) reads back as zero roots.
    "GEOMETRIC_CURVE_SET": _b_geometric_set,
    "GEOMETRIC_SET": _b_geometric_set,
}


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def stream_read_step(
    filepath: str | Path,
    *,
    local_pool: bool = True,
    tolerant: bool = False,
    on_total=None,
    skipped: Counter | None = None,
) -> Iterator[Geometry]:
    """Lazily stream a STEP file, yielding one :class:`Geometry` per solid.

    Each yielded ``Geometry`` wraps a :class:`~ada.geom.surfaces.ClosedShell`
    built from the solid's ``MANIFOLD_SOLID_BREP``, ready to hand to
    ``active_backend().build(geom)`` for tessellation.

    Parameters
    ----------
    filepath:
        Path to the ``.step`` / ``.stp`` file.
    local_pool:
        When ``True`` (default) the entity pool is cleared at every solid
        boundary — constant memory, valid only for files whose solids are
        written as self-contained, bottom-up contiguous blocks (definitions
        precede references), which is what the adapy streaming emitter produces.

        When ``False`` the reader does a two-pass deferred resolution (load the
        whole entity table, then resolve each solid). This holds the full pool
        but correctly handles **forward references** — a ``MANIFOLD_SOLID_BREP``
        written before its shell/faces/points, which is how OpenCASCADE and most
        other writers emit STEP. Use ``False`` for arbitrary STEP.
    tolerant:
        When ``True`` a solid using an unsupported surface/curve (e.g. a spherical
        or rational-B-spline face) is *skipped* and the reader keeps going, instead
        of raising ``StepStreamUnsupported``. Lets a large mixed CAD file read its
        supported solids kernel-free rather than dropping the whole file to OCC (and
        OOM-ing); a one-line summary of what was skipped is logged at the end.
    on_total:
        Optional callback ``on_total(n_roots)`` fired once (two-pass paths only) after
        the index scan, before any solid is yielded — lets a caller show conversion
        progress against the total solid count.
    skipped:
        Optional counter that receives the solids ``tolerant`` skips, by reason; complete
        when the stream is exhausted.
    """
    filepath = Path(filepath)
    if skipped is None:
        skipped = Counter()

    if not local_pool:
        yield from _read_two_pass(filepath, tolerant=tolerant, skipped=skipped, on_total=on_total)
        _log_skips(filepath, skipped)
        return

    # The assembly records (NAUO / CDSR / ITEM_DEFINED_TRANSFORMATION) usually FOLLOW the
    # solids they place, so the per-instance world transforms + product names come from a
    # cheap structure-only pre-scan (see _scan_assembly_structure) rather than the pool.
    angles: dict[int, float] = {}
    tmap, prod_names = _scan_assembly_structure(filepath, angles)
    operands = _scan_operand_ids(filepath)

    pool: dict[int, _Rec] = {}
    resolver = _Resolver(pool)
    n_solids = 0

    with filepath.open("r", encoding="utf-8", errors="replace") as fh:
        for stmt in _iter_statements(fh):
            parsed = _parse_statement(stmt)
            if parsed is None:
                # header keywords (ISO-10303-21, HEADER, DATA, ENDSEC, ...) and
                # complex/instance records starting with '(' — not geometry roots.
                continue
            inst_id, etype, args = parsed

            root = _ROOT_BUILDERS.get(etype)
            if root is not None and inst_id not in operands:
                name = _solid_name(args, n_solids, prod_names.get(inst_id))
                resolver.angle_scale = angles.get(inst_id, 1.0)
                geom = _try_resolve_root(resolver, name, root, args, tolerant=tolerant, skipped=skipped)
                if geom is not None:
                    n_solids += 1
                    yield from _yield_instances(name, geom, None, tmap.get(inst_id))
                pool.clear()  # per-root clear: constant memory, bottom-up only
                resolver.reset_cache()
                continue

            pool[inst_id] = _Rec(etype, args)
    _log_skips(filepath, skipped)


def _parse_statement(stmt: str):
    """Parse one Part-21 statement into (instance_id, type, args), or None for
    header keywords. A *complex* record ``#id=(NAME(..)NAME(..)..)`` (how STEP
    encodes rational B-splines) returns type ``_COMPLEX`` with args a dict
    ``{NAME: subargs}``."""
    m = _HEADER_RE.match(stmt)
    if m is not None:
        args, _ = _parse_seq(stmt, m.end(), ")")  # m.end() is just past the '('
        return int(m.group(1)), m.group(2), args
    cm = _COMPLEX_RE.match(stmt)
    if cm is None:
        return None
    return int(cm.group(1)), _COMPLEX, _parse_complex(stmt, cm.end())  # cm.end() just past the outer '('


def _parse_complex(s: str, i: int) -> dict:
    """Parse a complex record body ``NAME(args)NAME(args)...)`` into {NAME: args}."""
    subs: dict[str, list] = {}
    n = len(s)
    while i < n:
        while i < n and s[i] in " \t\r\n":
            i += 1
        if i >= n or s[i] == ")":
            break
        j = i
        while j < n and (s[j].isalnum() or s[j] == "_"):
            j += 1
        name = s[i:j]
        while j < n and s[j] in " \t\r\n":  # pretty-printed ``NAME ( args )``
            j += 1
        if j >= n or s[j] != "(":
            break
        args, i = _parse_seq(s, j + 1, ")")  # s[j] == '('
        subs[name] = args
    return subs


def _solid_name(args: list, n_solids: int, product: str | None = None) -> str:
    # The owning STEP PRODUCT name always wins (this is the meaningful part tag
    # and what step2glb uses, so the two engines' parts line up by name); fall
    # back to the solid's own MANIFOLD_SOLID_BREP name, then a generic ordinal.
    own = args[0] if args and isinstance(args[0], str) and args[0] else None
    return product or own or f"solid_{n_solids + 1}"


def _yield_instances(name: str, geom, color, tmap_entry):
    """Yield ONE Geometry for this (single) solid, carrying its list of world-placement
    matrices plus the matching assembly paths. ``tmap_entry`` is ``(mats, paths)`` (one
    4x4 + one root-first path per placed instance) or None for the single, no-transform
    case. The downstream tessellator meshes the local shell ONCE and applies each matrix
    to that mesh, so a part instanced N times meshes once. A lone identity matrix
    collapses to ``transforms=None`` so flat files and single-instance solids are
    byte-for-byte unchanged."""
    import numpy as np

    mats, paths = tmap_entry if tmap_entry else (None, None)
    if mats and len(mats) == 1 and np.allclose(mats[0], np.eye(4), atol=1e-12):
        mats, paths = None, None
    yield Geometry(id=name, geometry=geom, color=color, transforms=(mats or None), instance_paths=(paths or None))


def _short_reason(ex: Exception) -> str:
    """A compact, groupable label for a skipped-solid summary."""
    s = str(ex)
    m = re.match(r"complex entity (\[[^\]]*\])", s)
    if m:
        return f"complex {m.group(1)}"
    # leading ALL-CAPS entity token, e.g. "SPHERICAL_SURFACE not yet ..." or
    # "entity type B_SPLINE_SURFACE ..."
    m = re.match(r"(?:entity type )?([A-Z][A-Z_0-9]{2,})", s)
    if m:
        return m.group(1)
    return s.split(" (")[0].split(";")[0][:40]


def _try_resolve_root(resolver: "_Resolver", name: str, root_builder, args: list, *, tolerant, skipped):
    """Build one root geometry (solid shell / surface model).

    A root the reader cannot build raises ``StepStreamUnsupported`` unless ``tolerant``, so the
    caller decides (``from_step(reader="auto")`` falls back to OCC, the other strict readers
    raise): an unsupported entity, and equally any other failure to resolve the root (a dangling
    reference, a malformed record), which is raised as ``StepStreamUnsupported`` chained to the
    original error. Only ``tolerant`` drops a root -- tallied in ``skipped`` and returned as None
    -- so the rest of the file still reads kernel-free; a strict read never loses a solid
    silently."""
    try:
        return root_builder(resolver, args)
    except StepStreamUnsupported as ex:
        if not tolerant:
            raise
        skipped[_short_reason(ex)] += 1
        return None
    except Exception as ex:  # noqa: BLE001 - a bad root: the caller's mode decides
        if not tolerant:
            raise StepStreamUnsupported(f"could not resolve {name!r}: {type(ex).__name__}: {ex}") from ex
        logger.warning(f"stream_read_step: skipping {name!r}: {ex}")
        skipped["error"] += 1
        return None


def _log_skips(filepath: Path, skipped) -> None:
    if skipped:
        total = sum(skipped.values())
        logger.info("stream_read_step: %s: skipped %d unsupported solid(s) — %s", filepath.name, total, dict(skipped))


# Files above this size resolve against an mmap + offset-index pool (parse each
# entity on demand) instead of materialising every entity as a parsed _Rec — the
# dict pool is ~7x the file size in Python objects (5+ GB on a 750 MB CAD assembly),
# which OOMs a worker pod. Small files keep the simpler/faster dict pool.
_LAZY_POOL_THRESHOLD = 64 * 1024 * 1024
_WS = frozenset(b" \t\r\n")


def _read_two_pass(
    filepath: Path, *, tolerant: bool = False, skipped=None, low_memory: bool | None = None, on_total=None
):
    """General STEP (forward references): resolve each root against the full entity
    table. Large files use a constant-memory mmap + offset-index pool so a worker pod
    stays within budget; small files use a plain parsed-entity dict."""
    if skipped is None:
        skipped = Counter()
    if low_memory is None:
        try:
            low_memory = filepath.stat().st_size > _LAZY_POOL_THRESHOLD
        except OSError:
            low_memory = False
    gen = _read_two_pass_lazy if low_memory else _read_two_pass_dict
    yield from gen(filepath, tolerant=tolerant, skipped=skipped, on_total=on_total)


def _read_two_pass_dict(filepath: Path, *, tolerant: bool, skipped, on_total=None):
    pool: dict[int, _Rec] = {}
    root_ids: list[int] = []
    operands: set[int] = set()
    styled_ids: list[int] = []
    cdsr_ids: list[int] = []
    srr_ids: list[int] = []
    rep_ids: list[int] = []
    sdr_ids: list[int] = []
    mapped_ids: list[int] = []
    nauo_ids: list[int] = []
    with filepath.open("r", encoding="utf-8", errors="replace") as fh:
        for stmt in _iter_statements(fh):
            parsed = _parse_statement(stmt)
            if parsed is None:
                continue
            inst_id, etype, args = parsed
            pool[inst_id] = _Rec(etype, args)
            if etype in _ROOT_BUILDERS:
                root_ids.append(inst_id)
                operands.update(_operand_ids(etype, args))
            elif etype == "STYLED_ITEM":
                styled_ids.append(inst_id)
            elif etype == "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION":
                cdsr_ids.append(inst_id)
            elif etype == "SHAPE_REPRESENTATION_RELATIONSHIP":
                srr_ids.append(inst_id)
            elif _is_shape_rep(etype):
                rep_ids.append(inst_id)
            elif etype == "SHAPE_DEFINITION_REPRESENTATION":
                sdr_ids.append(inst_id)
            elif etype == "MAPPED_ITEM":
                mapped_ids.append(inst_id)
            elif etype == "NEXT_ASSEMBLY_USAGE_OCCURRENCE":
                nauo_ids.append(inst_id)

    root_ids = [rid for rid in root_ids if rid not in operands]
    colour_map = _build_colour_map(pool.get, styled_ids)
    angles: dict[int, float] = {}
    tmap, prod_names = _build_transform_map(
        pool.get,
        root_ids,
        cdsr_ids,
        srr_ids,
        rep_ids,
        sdr_ids,
        global_scale=detect_step_length_unit_scale(filepath),
        mapped_ids=mapped_ids,
        nauo_ids=nauo_ids,
        angles=angles,
    )
    if on_total is not None:
        on_total(len(root_ids))
    angle_scale = _detect_plane_angle_scale(pool.get, rep_ids, all_recs=pool.values())
    resolver = _Resolver(pool, angle_scale=angle_scale)
    n_solids = 0
    for rid in root_ids:
        rec = pool[rid]
        name = _solid_name(rec.args, n_solids, prod_names.get(rid))
        resolver.reset_cache()
        resolver.angle_scale = angles.get(rid, angle_scale)
        geom = _try_resolve_root(resolver, name, _ROOT_BUILDERS[rec.type], rec.args, tolerant=tolerant, skipped=skipped)
        if geom is None:
            continue
        n_solids += 1
        color = _as_color(colour_map.get(rid))
        yield from _yield_instances(name, geom, color, tmap.get(rid))


def _stmt_end(mm, start: int, n: int) -> int:
    """Byte index of the statement-terminating ';' at/after ``start`` (a ';' inside a
    single-quoted string doesn't terminate). Returns ``n`` if there is none."""
    end = mm.find(b";", start)
    if end < 0:
        return n
    while mm[start:end].count(b"'") & 1:  # the ';' fell inside an open string
        nxt = mm.find(b";", end + 1)
        if nxt < 0:
            return n
        end = nxt
    return end


def _read_statement_at(mm, start: int, n: int) -> str:
    return mm[start : _stmt_end(mm, start, n)].decode("utf-8", "replace")


# Initial ``pread`` window for one entity statement. Most STEP entities are well under
# this; the rare larger one (e.g. a B-spline surface with many poles) grows by doubling.
_PREAD_CHUNK = 8192


def _stmt_end_bytes(buf: bytes) -> int:
    """Index of the terminating ';' in the chunk ``buf`` (a ';' inside a single-quoted
    string doesn't count). ``buf`` starts AT the entity offset, mirroring ``_stmt_end``'s
    ``mm[start:end]`` quote-parity check. Returns -1 when the terminator can't yet be
    decided — no ';' at all, OR the scan ran out of bytes inside an open quote — so the
    caller grows the window and retries."""
    end = buf.find(b";")
    if end < 0:
        return -1
    while buf.count(b"'", 0, end) & 1:  # the ';' fell inside an open string
        nxt = buf.find(b";", end + 1)
        if nxt < 0:
            return -1  # open quote runs past the chunk -> need more bytes
        end = nxt
    return end


def _read_statement_pread(fd: int, offset: int, file_size: int) -> str:
    """Read the entity statement starting at ``offset`` via ``os.pread``, growing the
    window until the terminating ';' is found or EOF. Unlike the mmap slice, the file
    pages this touches stay in the reclaimable OS page cache and never enter the process
    address space / VmRSS — which is what the worker memory caps measure."""

    chunk = _PREAD_CHUNK
    while True:
        buf = _pread(fd, chunk, offset)
        end = _stmt_end_bytes(buf)
        if end >= 0:
            return buf[:end].decode("utf-8", "replace")
        # No terminator yet. If the read came up short, we are at EOF: return the rest
        # (matches ``_stmt_end`` returning ``n`` for an unterminated final statement).
        if len(buf) < chunk or offset + len(buf) >= file_size:
            return buf.decode("utf-8", "replace")
        chunk *= 2


def _is_kw_byte(b: int) -> bool:
    return (0x41 <= b <= 0x5A) or (0x61 <= b <= 0x7A) or (0x30 <= b <= 0x39) or b == 0x5F


# Free-behind tuning for the linear offset scan: every ``_SCAN_FREE_STEP`` bytes,
# ``MADV_DONTNEED`` the pages already passed (keeping a ``_SCAN_FREE_MARGIN`` look-behind
# so the statement currently being read is never dropped). Bounds the scan's file
# residency to ~these few MB instead of the whole (700 MB+) file — the last big chunk of
# the "parent at ~2.1 GB before tessellation" peak. Mirrors sin_reader's scan pattern.
_SCAN_FREE_STEP = 32 << 20
_SCAN_FREE_MARGIN = 1 << 20


def _scan_offset_index(mm, kinds=None):
    """One linear pass: record (id -> byte offset) for every ``#id=…`` entity plus the
    ids of the geometry roots. Uses array.array (raw int64 — no per-int Python object
    blow-up), so the index of an 11 M-entity file is ~170 MB, not gigabytes.

    This pass only *records* offsets — it never resolves a reference (entities may point
    in any direction; that is handled later by random-access ``os.pread`` over the full
    index). Because the byte walk itself is strictly left-to-right, pages already scanned
    are dropped from RSS via ``MADV_DONTNEED`` as we go, so the whole file never stays
    resident. ``kinds``: the entity types to take as roots, all the reader builds by default."""
    import array
    import mmap as _mmap

    page = _mmap.PAGESIZE
    freed = 0
    kinds = _ROOT_BUILDERS if kinds is None else kinds

    def _free_behind(upto: int) -> None:
        nonlocal freed
        target = ((upto - _SCAN_FREE_MARGIN) // page) * page
        if target > freed:
            try:
                mm.madvise(_mmap.MADV_DONTNEED, freed, target - freed)
            except (AttributeError, OSError, ValueError):
                pass
            freed = target

    ids = array.array("q")
    offs = array.array("q")
    roots: list[int] = []
    operands: set[int] = set()
    styled: list[int] = []  # STYLED_ITEM ids — resolved to per-solid colours later
    cdsr: list[int] = []  # CONTEXT_DEPENDENT_SHAPE_REPRESENTATION ids — assembly transforms
    srr: list[int] = []  # standalone SHAPE_REPRESENTATION_RELATIONSHIP ids
    reps: list[int] = []  # ids of the shape representations (solid -> geom rep)
    sdr: list[int] = []  # SHAPE_DEFINITION_REPRESENTATION ids (rep -> product, for tree names)
    mapped: list[int] = []  # MAPPED_ITEM ids — places of whole representations
    nauo: list[int] = []  # NEXT_ASSEMBLY_USAGE_OCCURRENCE ids — which products are parts of others
    n = len(mm)
    pos = 0
    while pos < n:
        end = _stmt_end(mm, pos, n)
        if end >= n:
            break
        s = pos
        while s < end and mm[s] in _WS:
            s += 1
        if s < end and mm[s] == 0x23:  # '#'
            k = s + 1
            while k < end and 0x30 <= mm[k] <= 0x39:
                k += 1
            if k > s + 1:
                rid = int(mm[s + 1 : k])
                ids.append(rid)
                offs.append(s)
                # locate the type keyword for root/styled detection: skip ws, '=', ws
                # (OCC writes "#33 = MANIFOLD_SOLID_BREP(...)" with spaces around '=').
                eq = k
                while eq < end and mm[eq] in _WS:
                    eq += 1
                if eq < end and mm[eq] == 0x3D:  # '='
                    m = eq + 1
                    while m < end and mm[m] in _WS:
                        m += 1
                    p = m
                    while p < end and _is_kw_byte(mm[p]):
                        p += 1
                    if p > m:
                        kw = mm[m:p].decode("ascii", "replace")
                        if kw in _ROOT_BUILDERS:
                            if kw in kinds:
                                roots.append(rid)
                            if kw in ("BOOLEAN_RESULT", "CSG_SOLID"):
                                parsed = _parse_statement(mm[s:end].decode("utf-8", "replace"))
                                operands.update(_operand_ids(kw, parsed[2]) if parsed else ())
                        elif kw == "STYLED_ITEM":
                            styled.append(rid)
                        elif kw == "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION":
                            cdsr.append(rid)
                        elif kw == "SHAPE_REPRESENTATION_RELATIONSHIP":
                            srr.append(rid)
                        elif _is_shape_rep(kw):
                            reps.append(rid)
                        elif kw == "SHAPE_DEFINITION_REPRESENTATION":
                            sdr.append(rid)
                        elif kw == "MAPPED_ITEM":
                            mapped.append(rid)
                        elif kw == "NEXT_ASSEMBLY_USAGE_OCCURRENCE":
                            nauo.append(rid)
        pos = end + 1
        if pos - freed >= _SCAN_FREE_STEP:
            _free_behind(pos)
    roots = [rid for rid in roots if rid not in operands]
    return ids, offs, roots, styled, cdsr, srr, reps, sdr, mapped, nauo


class _OffsetPool:
    """Drop-in for the entity dict: ``get(id)`` looks up the entity's byte offset (binary
    search over the spilled, sorted id array) and parses the statement on demand. The
    _Resolver caches the BUILT object per solid, so each entity is parsed about once.

    Two backends: ``fd`` mode reads each statement with ``os.pread`` so the 700 MB+ file
    never enters the process address space (pages live in the reclaimable OS page cache,
    off VmRSS — the default for the streaming reader); ``mm`` mode slices an open mmap
    (kept for callers that already hold one)."""

    def __init__(self, ids_sorted, offs_sorted, *, fd=None, file_size=0, mm=None, owns_fd=False):
        self._ids = ids_sorted
        self._offs = offs_sorted
        self._fd = fd
        self._owns_fd = owns_fd
        self._file_size = file_size
        self._mm = mm
        self._n = len(mm) if mm is not None else file_size

    def close(self) -> None:
        """Close the pread fd when this pool opened it (``owns_fd``). The memmapped index
        arrays drop with the pool; an mmap passed in by the caller is the caller's to close."""
        import os

        if self._owns_fd and self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
        self._fd = None

    def get(self, rid):
        import numpy as np

        i = int(np.searchsorted(self._ids, rid))
        if i >= self._ids.shape[0] or self._ids[i] != rid:
            return None
        off = int(self._offs[i])
        if self._fd is not None:
            stmt = _read_statement_pread(self._fd, off, self._file_size)
        else:
            stmt = _read_statement_at(self._mm, off, self._n)
        parsed = _parse_statement(stmt)
        if parsed is None:
            return None
        return _Rec(parsed[1], parsed[2])


class StreamIndex:
    """The one-time, **picklable** result of indexing a large STEP file: the spilled
    id→offset index (two memmappable tempfiles) + the per-solid colour / world-transform /
    product-name maps + the ordered list of root ids.

    ``open_pool()`` (re)binds an :class:`_OffsetPool` in ANY process — the parent for the
    serial generator, or each worker for the parallel build — by reopening the STEP file
    and memmapping the index tempfiles (shared OS page cache, so N workers don't multiply
    RSS). ``build_one_solid(idx, pool, resolver, rid, seq)`` is then stateless across
    solids, so workers can build solids by id in any order with no per-solid cross-process
    geometry transfer (only a root id crosses the boundary).

    Pickling carries the maps (one-time, ~tens of MB) to a spawn worker; only the creating
    process OWNS the tempfiles — an unpickled copy never unlinks them (``_owns=False``)."""

    __slots__ = (
        "step_path",
        "idx_ids_path",
        "idx_offs_path",
        "file_size",
        "roots",
        "colour_map",
        "tmap",
        "prod_names",
        "tolerant",
        "angle_scale",
        "angles",
        "_owns",
    )

    def __init__(
        self,
        step_path,
        idx_ids_path,
        idx_offs_path,
        file_size,
        roots,
        colour_map,
        tmap,
        prod_names,
        tolerant,
        angle_scale=1.0,
        angles=None,
    ):
        self.step_path = str(step_path)
        self.idx_ids_path = idx_ids_path
        self.idx_offs_path = idx_offs_path
        self.file_size = file_size
        self.roots = roots
        self.colour_map = colour_map
        self.tmap = tmap
        self.prod_names = prod_names
        self.tolerant = tolerant
        self.angle_scale = angle_scale
        self.angles = angles or {}  # of the solids whose own unit for plane angles is another
        self._owns = True  # the creating process unlinks the tempfiles; pickled copies don't

    def __getstate__(self):
        return {k: getattr(self, k) for k in self.__slots__ if k != "_owns"}

    def __setstate__(self, state):
        for k, v in state.items():
            setattr(self, k, v)
        self._owns = False  # a worker's copy must NOT unlink the parent's tempfiles

    def open_pool(self):
        """Reopen the STEP fd (pread) + memmap the spilled index → ``(pool, resolver)``.
        Call once per process; close the returned pool when done (``pool.close()``)."""
        import os

        import numpy as np

        fd = os.open(self.step_path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        if self.idx_ids_path is not None:
            ids_mm = np.memmap(self.idx_ids_path, dtype=np.int64, mode="r")
            offs_mm = np.memmap(self.idx_offs_path, dtype=np.int64, mode="r")
        else:  # empty file
            ids_mm = np.empty(0, dtype=np.int64)
            offs_mm = np.empty(0, dtype=np.int64)
        pool = _OffsetPool(ids_mm, offs_mm, fd=fd, file_size=self.file_size, owns_fd=True)
        return pool, _Resolver(pool, angle_scale=self.angle_scale)

    def close(self):
        """Unlink the spilled index tempfiles (creating process only)."""
        import os

        if not self._owns:
            return
        for p in (self.idx_ids_path, self.idx_offs_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass
        self.idx_ids_path = self.idx_offs_path = None


def prepare_stream_index(filepath, *, tolerant: bool, on_total=None, kinds=None) -> StreamIndex:
    """Do the one-time, serial setup for a large STEP file and return a picklable
    :class:`StreamIndex`: scan the offset index, spill it to disk, and build the
    colour / world-transform / product-name maps. This is the only work the conversion
    PARENT must do serially; the per-solid parse+build is then parallelised by handing the
    StreamIndex to workers (each calls :meth:`StreamIndex.open_pool` + ``build_one_solid``).
    ``kinds`` restricts it to roots of these entity types.

    The scan keeps the file off VmRSS (munmap right after the linear pass + free-behind);
    entity reads go through ``os.pread``. The index tempfiles are NOT unlinked here —
    ownership transfers to ``StreamIndex.close()`` after every consumer (parent + workers)
    has finished, so a spawned worker can still memmap them."""
    import mmap
    import os
    import tempfile

    import numpy as np

    filepath = Path(filepath)
    fh = open(filepath, "rb")  # noqa: SIM115 - closed in finally once the maps are built
    fd = fh.fileno()
    mm = mmap.mmap(fd, 0, access=mmap.ACCESS_READ)
    file_size = mm.size()
    # The scan is a single forward pass: hint the kernel to read ahead + drop pages behind.
    try:
        mm.madvise(mmap.MADV_SEQUENTIAL)
    except (AttributeError, OSError):
        pass
    p_i = p_o = None
    try:
        ids_arr, offs_arr, roots, styled, cdsr, srr, reps, sdr, mapped, nauo = _scan_offset_index(mm, kinds)
        _mem_probe("after scan (mmap live)", step_path=filepath)
        # The scan is the only mmap consumer; drop the file mapping immediately (~700 MB+
        # on a large assembly) so argsort/spill + every later read run off VmRSS via pread.
        mm.close()
        mm = None
        _mem_probe("after scan munmap", step_path=filepath)
        ids_np = np.frombuffer(ids_arr, dtype=np.int64)
        order = np.argsort(ids_np, kind="stable")
        if ids_np.size:
            fd_i, p_i = tempfile.mkstemp(suffix=".ada_idx_ids")
            fd_o, p_o = tempfile.mkstemp(suffix=".ada_idx_offs")
            os.close(fd_i)
            os.close(fd_o)
            # Reorder + spill one array at a time, freeing each before the next (~2x, not
            # ~5x, the index transient).
            ids_np[order].tofile(p_i)
            del ids_np, ids_arr
            offs_np = np.frombuffer(offs_arr, dtype=np.int64)
            offs_np[order].tofile(p_o)
            del offs_np, offs_arr, order
            ids_mm = np.memmap(p_i, dtype=np.int64, mode="r")
            offs_mm = np.memmap(p_o, dtype=np.int64, mode="r")
        else:  # empty file
            del ids_np, ids_arr, offs_arr, order
            ids_mm = np.empty(0, dtype=np.int64)
            offs_mm = np.empty(0, dtype=np.int64)
        idx_paths = [p for p in (p_i, p_o) if p]
        pool = _OffsetPool(ids_mm, offs_mm, fd=fd, file_size=file_size)
        _mem_probe("after index spill+pread pool", step_path=filepath, idx_paths=idx_paths)
        colour_map = _build_colour_map(pool.get, styled)
        _mem_probe("after colour_map", step_path=filepath, idx_paths=idx_paths, sized={"colour_map": colour_map})
        angles: dict[int, float] = {}
        tmap, prod_names = _build_transform_map(
            pool.get,
            roots,
            cdsr,
            srr,
            reps,
            sdr,
            global_scale=detect_step_length_unit_scale(filepath),
            mapped_ids=mapped,
            nauo_ids=nauo,
            angles=angles,
        )
        _mem_probe(
            "after transform_map",
            step_path=filepath,
            idx_paths=idx_paths,
            sized={"tmap": tmap, "colour_map": colour_map},
        )
        angle_scale = _detect_plane_angle_scale(pool.get, reps)
        angles = {rid: scale for rid, scale in angles.items() if scale != angle_scale}
        if on_total is not None:
            on_total(len(roots))
        # Drop the prepare-local memmaps + pool; consumers rebind fresh ones via open_pool().
        del ids_mm, offs_mm, pool
    finally:
        if mm is not None:  # early error before the post-scan munmap
            mm.close()
        fh.close()  # the prepare fd; consumers reopen the file in open_pool()
    return StreamIndex(
        filepath,
        p_i,
        p_o,
        file_size,
        roots,
        colour_map,
        tmap,
        prod_names,
        tolerant,
        angle_scale=angle_scale,
        angles=angles,
    )


def build_one_solid(idx: StreamIndex, pool, resolver, rid: int, seq: int, *, skipped):
    """Build the single ``ada.geom`` :class:`Geometry` for root ``rid`` (position ``seq`` in
    ``idx.roots``), carrying its colour + per-instance world transforms — exactly what the
    serial reader yields for that solid. Returns the Geometry or None (unresolved / dropped).

    Stateless across solids (the only per-solid state is ``resolver``'s cache, reset here),
    so a worker can call it for any ``rid`` in any order. ``seq`` is the deterministic
    ordinal used only for the generic ``solid_N`` fallback name (named solids ignore it)."""
    rec = pool.get(rid)
    if rec is None:
        return None
    name = _solid_name(rec.args, seq, idx.prod_names.get(rid))
    resolver.reset_cache()
    resolver.angle_scale = idx.angles.get(rid, idx.angle_scale)
    geom = _try_resolve_root(resolver, name, _ROOT_BUILDERS[rec.type], rec.args, tolerant=idx.tolerant, skipped=skipped)
    if geom is None:
        return None
    color = _as_color(idx.colour_map.get(rid))
    # _yield_instances yields exactly one Geometry per solid (its instance transforms attached).
    return next(iter(_yield_instances(name, geom, color, idx.tmap.get(rid))), None)


def root_face_count(pool, rid: int) -> int:
    """Cheap complexity proxy for a root solid: the number of faces in its shell(s), read
    straight from the shell entity — ~1-2 ``pool.get`` (preads), NO full geometry build.

    A solid's tessellation cost grows with its face count (and B-spline grid sizes, not
    counted here — face count alone is a good first-order proxy for the many-faced dense
    parts that dominate the long tail). Used by the optional LPT scheduler to dispatch the
    heaviest solids first. Handles the common roots — MANIFOLD_SOLID_BREP / BREP_WITH_VOIDS
    / FACETED_BREP (a single CLOSED_SHELL), SHELL_BASED_SURFACE_MODEL (a list of shells) —
    by summing the faces of every shell referenced (directly or in a list) from the root.
    Returns 1 on anything it can't read (a neutral weight)."""
    rec = pool.get(rid)
    if rec is None:
        return 1

    def _shell_faces(ref_id) -> int:
        s = pool.get(ref_id)
        if s is None:
            return 0
        if s.type in ("CLOSED_SHELL", "OPEN_SHELL") and len(s.args) >= 2 and isinstance(s.args[1], (list, tuple)):
            return len(s.args[1])
        return 0

    total = 0
    for a in rec.args:
        if isinstance(a, _Ref):
            total += _shell_faces(a.id)
        elif isinstance(a, (list, tuple)):
            for it in a:
                if isinstance(it, _Ref):
                    total += _shell_faces(it.id)
    return max(total, 1)


def _read_two_pass_lazy(filepath: Path, *, tolerant: bool, skipped, on_total=None, kinds=None):
    """Serial streaming read (import-to-Assembly path + the reference oracle): index once,
    then build + yield one Geometry per root. The parallel GLB path reuses the SAME
    ``prepare_stream_index`` / ``build_one_solid`` pieces across worker processes."""
    idx = prepare_stream_index(filepath, tolerant=tolerant, on_total=on_total, kinds=kinds)
    pool, resolver = idx.open_pool()
    idx_paths = [p for p in (idx.idx_ids_path, idx.idx_offs_path) if p]
    try:
        for seq, rid in enumerate(idx.roots):
            if seq == 0 or (seq + 1) % 1000 == 0:
                _mem_probe(f"streaming solid #{seq + 1}", step_path=idx.step_path, idx_paths=idx_paths)
            geom = build_one_solid(idx, pool, resolver, rid, seq, skipped=skipped)
            if geom is not None:
                yield geom
    finally:
        pool.close()
        idx.close()


def read_roots_of_kinds(filepath, kinds) -> Iterator[Geometry]:
    """The roots of a file that are of the entity types ``kinds``, read strictly, with what they refer to. The rest of
    the file is indexed and not parsed, so memory does not grow with the solids in it."""
    yield from _read_two_pass_lazy(Path(filepath), tolerant=False, skipped=Counter(), kinds=frozenset(kinds))


# --------------------------------------------------------------------------- #
# Assembly-structure pre-scan for the bounded-memory ``local_pool`` reader.
#
# The single-pass reader clears its entity pool at every solid, and the records that
# place a solid in the world (NAUO / CONTEXT_DEPENDENT_SHAPE_REPRESENTATION /
# ITEM_DEFINED_TRANSFORMATION, plus the representation contexts that carry per-rep length
# units) are normally written AFTER the solids. So, before the main pass, a byte-level
# scan collects just those records -- O(products + placed instances), never the B-rep
# geometry -- and the very same ``_build_transform_map`` the two-pass readers use turns
# them into per-solid world matrices + product names.
#
# Scan 1 finds the seed records by type (shape representations / SRR / CDSR / SDR) and the root solid ids.
# Then closure scans pull in exactly what the seeds reference (rep_rel complexes, IDTs,
# AXIS2_PLACEMENT_3D + their points, contexts + units, the product chain), following refs
# selectively so the walk never descends into a solid's geometry. A record usually
# references ids written after it (top-down writers) or just before it (bottom-up), so the
# closure settles in one or two extra scans. Each scan reads the file in fixed chunks via
# pread with C-level regex matching: no per-character Python loop, no mmap residency.
# --------------------------------------------------------------------------- #
_ASM_SEED_TYPES = (
    "SHAPE_REPRESENTATION_RELATIONSHIP",
    "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION",
    "SHAPE_DEFINITION_REPRESENTATION",
    "MAPPED_ITEM",
    "NEXT_ASSEMBLY_USAGE_OCCURRENCE",
)
_ASM_SCAN_CHUNK = 8 << 20
_ASM_SCAN_OVERLAP = 4096  # > the longest statement head the regexes match
_ASM_HEAD_RE = re.compile(rb"#(\d+)[ \t\r\n]*=")
# Geometry builders the closure must not descend through (a placement only needs its
# AXIS2_PLACEMENT_3D -> CARTESIAN_POINT / DIRECTION chain).
_ASM_NO_FOLLOW = frozenset(_ROOT_BUILDERS) | (frozenset(_BUILDERS) - {"AXIS2_PLACEMENT_3D"})


def _asm_seed_re():
    kws = sorted(set(_ASM_SEED_TYPES) | set(_ROOT_BUILDERS), key=len, reverse=True)
    alt = b"|".join([*(k.encode("ascii") for k in kws), rb"[A-Z_]*SHAPE_REPRESENTATION"])
    return re.compile(rb"#(\d+)[ \t\r\n]*=[ \t\r\n]*(" + alt + rb")[ \t\r\n]*\(")


def _iter_chunk_matches(fd: int, file_size: int, pattern, chunk: int | None = None):
    """Yield ``(match, absolute_offset_of_match)`` for every ``pattern`` match in the file,
    reading fixed-size chunks with a small overlap so a statement head straddling a chunk
    boundary is matched exactly once (in the window where it starts)."""
    chunk = chunk or _ASM_SCAN_CHUNK
    pos = 0
    while pos < file_size:
        buf = _pread(fd, chunk + _ASM_SCAN_OVERLAP, pos)
        if not buf:
            break
        limit = chunk if len(buf) > chunk else len(buf)
        for m in pattern.finditer(buf):
            if m.start() >= limit:
                break
            yield m, pos + m.start()
        pos += limit


def _asm_follow_refs(rec: _Rec):
    """The refs of a structure record the closure needs to resolve.

    Representations (``NAME(name, (items...), context)``) contribute only their context:
    their items are the solids themselves (or placements that the IDTs reference
    directly). Geometry records are never followed, except a placement's points."""
    if rec.type in _ASM_NO_FOLLOW:
        return ()
    args = rec.args
    if rec.type != _COMPLEX and isinstance(args, list) and len(args) >= 3 and isinstance(args[1], (list, tuple)):
        if rec.type.endswith("REPRESENTATION"):
            for v in reversed(args):
                if isinstance(v, _Ref):
                    return (v.id,)
            return ()
    if rec.type == _COMPLEX and isinstance(args, dict):
        return tuple(_iter_refs(list(args.values())))
    return tuple(_iter_refs(args))


_OPERANDS_RE = re.compile(rb"#(\d+)[ \t\r\n]*=[ \t\r\n]*(BOOLEAN_RESULT|CSG_SOLID)[ \t\r\n]*\(")


def _scan_operand_ids(filepath: Path) -> set[int]:
    """The solids of the file that are part of a boolean. They are written before it, so the single-pass reader
    has to know them beforehand."""
    import os

    operands: set[int] = set()
    fd = os.open(str(filepath), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        file_size = os.fstat(fd).st_size
        for _, off in _iter_chunk_matches(fd, file_size, _OPERANDS_RE):
            parsed = _parse_statement(_read_statement_pread(fd, off, file_size))
            if parsed is not None:
                operands.update(_operand_ids(parsed[1], parsed[2]))
    finally:
        os.close(fd)
    return operands


#: What has a plane angle among its own numbers.
_WITH_ANGLES = frozenset({"CONICAL_SURFACE", "TRIMMED_CURVE", "REVOLVED_AREA_SOLID", "RIGHT_CIRCULAR_CONE"})
_ANGLE_UNIT_TYPES = ("PLANE_ANGLE_MEASURE_WITH_UNIT", "MEASURE_WITH_UNIT", "GLOBAL_UNIT_ASSIGNED_CONTEXT", "SI_UNIT")
_STRUCTURE_RE = re.compile(
    rb"#(\d+)[ \t\r\n]*=[ \t\r\n]*(?:(MAPPED_ITEM|REPRESENTATION_MAP|SHAPE_REPRESENTATION_RELATIONSHIP"
    rb"|[A-Z_]*SHAPE_REPRESENTATION|"
    + b"|".join(
        sorted((k.encode() for k in {*_ROOT_BUILDERS, *_WITH_ANGLES, *_ANGLE_UNIT_TYPES}), key=len, reverse=True)
    )
    + rb")[ \t\r\n]*\(|\([ \t\r\n]*[A-Z_0-9]+_(?:UNIT|CONTEXT)[ \t\r\n]*\()"
)


_USE_RE = re.compile(rb"#(\d+)[ \t\r\n]*=[ \t\r\n]*NEXT_ASSEMBLY_USAGE_OCCURRENCE[ \t\r\n]*\(")


def uses_a_part_twice(filepath) -> bool:
    """Whether an assembly of the file, or several, use one part more than once. True when it cannot be read."""
    import os

    seen: set[int] = set()
    try:
        fd = os.open(str(filepath), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        return True
    try:
        size = os.fstat(fd).st_size
        for _, off in _iter_chunk_matches(fd, size, _USE_RE):
            _, _, args = _parse_statement(_read_statement_pread(fd, off, size))
            part = [v.id for v in args if isinstance(v, _Ref)][1:2]
            if not part or part[0] in seen:
                return True
            seen.add(part[0])
    finally:
        os.close(fd)
    return False


class RepresentationSurvey(NamedTuple):
    """What the shape representations of a STEP file have, by :func:`survey_representations`."""

    #: The MAPPED_ITEMs that place a body, itself or by way of a representation with mapped items of its own. The
    #: others place annotations, curves or nothing.
    mapped_bodies: int
    #: The units for plane angles, in radians, of those with a body; empty when the file has nothing with an angle.
    angle_units: frozenset[float]


def survey_representations(
    filepath, no_bodies: frozenset[str] = frozenset({"GEOMETRIC_CURVE_SET"})
) -> RepresentationSurvey:
    """One pass over a file for what is said of it in :class:`RepresentationSurvey`. A body is a root the reader takes,
    but for those in ``no_bodies``."""
    import os

    roots: set[int] = set()
    items: dict[int, list[int]] = {}  # representation -> its items
    linked: dict[int, set[int]] = {}
    source: dict[int, int] = {}  # REPRESENTATION_MAP -> representation
    mapped: dict[int, int] = {}  # MAPPED_ITEM -> REPRESENTATION_MAP
    units: dict[int, _Rec] = {}
    context: dict[int, int | None] = {}  # representation -> its context
    angular = False
    fd = os.open(str(filepath), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        file_size = os.fstat(fd).st_size
        for m, off in _iter_chunk_matches(fd, file_size, _STRUCTURE_RE):
            rid, kind = int(m.group(1)), (m.group(2) or b"").decode("ascii")
            angular = angular or kind in _WITH_ANGLES
            if kind in _ROOT_BUILDERS:
                if kind not in no_bodies:
                    roots.add(rid)
                continue
            if kind in _WITH_ANGLES:
                continue
            parsed = _parse_statement(_read_statement_pread(fd, off, file_size))
            if parsed is None:
                continue
            if not kind or kind in _ANGLE_UNIT_TYPES:
                units[rid] = _Rec(parsed[1], parsed[2])
                continue
            if _is_shape_rep(kind):
                rec = _Rec(kind, parsed[2])
                items[rid], context[rid] = _items_of(rec), _representation_context_id(rec)
                continue
            refs = [v.id for v in parsed[2] if isinstance(v, _Ref)]
            if kind == "MAPPED_ITEM" and refs:
                mapped[rid] = refs[0]
            elif kind == "REPRESENTATION_MAP" and refs:
                source[rid] = refs[-1]
            elif len(refs) > 1:
                linked.setdefault(refs[0], set()).add(refs[1])
                linked.setdefault(refs[1], set()).add(refs[0])
    finally:
        os.close(fd)

    placed: dict[int, bool] = {}  # representation -> whether it has a body

    def has_body(rep: int) -> bool:
        if rep not in placed:
            placed[rep] = False  # also for one that holds itself
            placed[rep] = any(
                item in roots or (item in mapped and has_body(source.get(mapped[item], -1)))
                for r in (rep, *linked.get(rep, ()))
                for item in items.get(r, ())
            )
        return placed[rep]

    in_shapes = {item for of_rep in items.values() for item in of_rep}
    n = sum(item in in_shapes and has_body(source.get(of, -1)) for item, of in mapped.items())
    contexts = {context[rep] for rep, of_rep in items.items() if angular and any(item in roots for item in of_rep)}
    angles = {_context_plane_angle_scale(units.get, units.get(ctx)) for ctx in contexts}
    return RepresentationSurvey(n, frozenset(round(a, 12) for a in angles if a is not None))


def _scan_assembly_structure(filepath: Path, angles: dict[int, float] | None = None):
    """``(tmap, prod_names)`` for the bounded-memory reader -- identical to what the
    two-pass readers compute with the full entity table (see ``_build_transform_map``),
    but holding only the assembly-structure records. Never raises: an unreadable file or
    structure just yields no transforms (every solid at its representation position). ``angles``, if given, gets the
    radians per plane-angle unit of each solid."""
    try:
        return _scan_assembly_structure_impl(filepath, {} if angles is None else angles)
    except Exception as ex:  # noqa: BLE001 - placement metadata must never break a read
        logger.warning(f"stream_read_step: assembly-structure scan of {filepath.name} failed ({ex}); no transforms")
        return {}, {}


def _scan_assembly_structure_impl(filepath: Path, angles: dict[int, float]):
    import os

    fd = os.open(str(filepath), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        file_size = os.fstat(fd).st_size
        recs: dict[int, _Rec] = {}
        root_ids: list[int] = []
        by_type: dict[str, list[int]] = {t: [] for t in _ASM_SEED_TYPES}
        rep_ids: list[int] = []

        def _take(rid: int, off: int) -> _Rec | None:
            parsed = _parse_statement(_read_statement_pread(fd, off, file_size))
            if parsed is None or parsed[0] != rid:
                return None
            rec = _Rec(parsed[1], parsed[2])
            recs[rid] = rec
            return rec

        for m, off in _iter_chunk_matches(fd, file_size, _asm_seed_re()):
            rid, kw = int(m.group(1)), m.group(2).decode("ascii")
            if kw in _ROOT_BUILDERS:
                root_ids.append(rid)
            elif _take(rid, off) is not None:
                (rep_ids if kw not in by_type else by_type[kw]).append(rid)

        if not rep_ids or not root_ids:
            return {}, {}  # no solid -> representation linkage: nothing to place or name

        root_set = set(root_ids)
        done = set(recs) | root_set
        pending: set[int] = set()
        for rec in recs.values():
            pending.update(r for r in _asm_follow_refs(rec) if r not in done)
        while pending:
            found = 0
            for m, off in _iter_chunk_matches(fd, file_size, _ASM_HEAD_RE):
                rid = int(m.group(1))
                if rid not in pending:
                    continue
                pending.discard(rid)
                done.add(rid)
                rec = _take(rid, off)
                if rec is None:
                    continue
                found += 1
                pending.update(r for r in _asm_follow_refs(rec) if r not in done)
                if not pending:
                    break
            if not found:
                break  # the rest are dangling references
    finally:
        os.close(fd)

    placed = _build_transform_map(
        recs.get,
        root_ids,
        by_type["CONTEXT_DEPENDENT_SHAPE_REPRESENTATION"],
        by_type["SHAPE_REPRESENTATION_RELATIONSHIP"],
        rep_ids,
        by_type["SHAPE_DEFINITION_REPRESENTATION"],
        global_scale=detect_step_length_unit_scale(filepath),
        mapped_ids=by_type["MAPPED_ITEM"],
        nauo_ids=by_type["NEXT_ASSEMBLY_USAGE_OCCURRENCE"],
        angles=angles,
    )
    of_the_file = _detect_plane_angle_scale(recs.get, rep_ids)
    for rid in root_ids:
        angles.setdefault(rid, of_the_file)
    return placed
