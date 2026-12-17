"""The user's journal: ``ada.hexpipe/partition-feedback@1`` documents and geometry-op lists, as typed ops.

The journal works on documents, never on folders: its input is a list of ``(name, document)``
pairs. A document is either a feedback document (``{"schema", "run_id", ..., "journal": [ops]}``,
one per save under the feed's ``journal/<run_id>/<seq>.json``) or a bare list of ops (a case's
geometry-op file). :func:`latest_feedback` reads them from a :class:`~ada.fem.hexpipe.store.FeedStore`.

Each op parses into a typed class (:data:`OP_TYPES`); an op kind the pipeline does not act on
(a mesh-stage setting) stays a plain :class:`JournalOp`. Every op keeps its raw ``params`` and
``targets``, so ``to_dict`` gives the input back unchanged. :func:`apply_journal` sorts the enabled
ops of all documents into what each stage consumes (:class:`JournalPlan`), with one row per op
saying where it went or why it is not applied.

Entities are referenced by LOCATOR (a point), never by a run's ids; resolving the locators against
geometry is the later stages' work, through the CAD backend.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Any, ClassVar, Mapping, Sequence

from ..models import Vec3, Veto

if TYPE_CHECKING:
    from ..store import FeedStore

FEEDBACK_SCHEMA = "ada.hexpipe/partition-feedback@1"

#: Geometry ops on the input bodies (applied by the reconstruction, before its one-part fuse).
GEOM_OP_KINDS = ("make_coplanar", "extend_face", "trim_by_plane")
#: Edge projections (spec level, by the reconstruction).
PROJECTION_KINDS = ("project_edge", "extend_and_fuse", "align_edge")
#: Ops resolved on the cells of the run they were made on.
CELL_OP_KINDS = ("exclude", "fuse_bodies", "cut_cell_by_edge_extrusion")


def _vec(v) -> Vec3 | None:
    if isinstance(v, (list, tuple)) and len(v) == 3:
        return (float(v[0]), float(v[1]), float(v[2]))
    return None


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _str(v) -> str | None:
    return str(v) if v is not None else None


@dataclass(frozen=True)
class Ref:
    """A reference to an entity: the body (and the run's cell/face/edge ids, informative only) and
    its locator, with whatever direction data the op gave."""

    body: str | None = None
    locator: Vec3 | None = None
    normal: Vec3 | None = None
    direction: Vec3 | None = None
    length: float | None = None
    offset: float | None = None
    run: str | None = None
    cell: str | None = None
    face: str | None = None
    edge: str | None = None

    @classmethod
    def parse(cls, d: Any) -> Ref:
        if isinstance(d, (list, tuple)):
            return cls(locator=_vec(d))
        if not isinstance(d, Mapping):
            return cls()
        return cls(
            body=_str(d.get("body")),
            locator=_vec(d.get("locator") if d.get("locator") is not None else d.get("point")),
            normal=_vec(d.get("normal")),
            direction=_vec(d.get("direction")),
            length=_num(d.get("length")),
            offset=_num(d.get("offset")),
            run=_str(d.get("run")),
            cell=_str(d.get("cell")),
            face=_str(d.get("face")),
            edge=_str(d.get("edge")),
        )


def _refs(v) -> tuple[Ref, ...]:
    return tuple(Ref.parse(x) for x in v) if isinstance(v, (list, tuple)) else ()


@dataclass(frozen=True)
class JournalOp:
    """One journal op. The base fields round-trip; subclasses add typed views of ``params``."""

    id: str | None
    op: str
    enabled: bool = True
    added_by: str | None = None
    note: str | None = None
    targets: tuple[Any, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    extra: Mapping[str, Any] = field(default_factory=dict)

    _BASE: ClassVar[tuple[str, ...]] = ("id", "op", "enabled", "added_by", "note", "targets", "params")

    @classmethod
    def _typed(cls, params: Mapping[str, Any], targets: Sequence[Any]) -> dict[str, Any]:
        return {}

    keys: tuple[str, ...] = ()  # the input's keys, in order (None: the canonical set)

    def to_dict(self) -> dict[str, Any]:
        base = {
            "id": self.id,
            "op": self.op,
            "enabled": self.enabled,
            "added_by": self.added_by,
            "targets": list(self.targets),
            "params": dict(self.params),
            "note": self.note,
        }
        keys = self.keys or tuple(k for k in base if base[k] is not None) + tuple(self.extra)
        out = {k: base[k] if k in base else self.extra[k] for k in keys}
        return copy.deepcopy(out)


def parse_op(d: Mapping[str, Any]) -> JournalOp:
    """One op dict -> its typed op (a plain :class:`JournalOp` for kinds not acted on)."""
    if not isinstance(d, Mapping) or not isinstance(d.get("op"), str):
        raise ValueError(f"not a journal op: {d!r}"[:200])
    params = copy.deepcopy(dict(d.get("params") or {}))
    targets = tuple(copy.deepcopy(list(d.get("targets") or [])))
    cls = OP_TYPES.get(d["op"], JournalOp)
    base = dict(
        id=_str(d.get("id")),
        op=d["op"],
        enabled=bool(d.get("enabled", True)),
        added_by=_str(d.get("added_by")),
        note=_str(d.get("note")),
        targets=targets,
        params=params,
        extra={k: copy.deepcopy(v) for k, v in d.items() if k not in JournalOp._BASE},
        keys=tuple(d),
    )
    return cls(**base, **cls._typed(params, targets))


# --- typed ops -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Exclude(JournalOp):
    """Remove whole bodies (each target point picks a cell of the body)."""

    points: tuple[Vec3, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {"points": tuple(p for p in (_vec((t or {}).get("point")) for t in targets) if p)}


@dataclass(frozen=True)
class FuseBodies(Exclude):
    """Weld and grind two bodies (two target points, one per body)."""

    mode: str = "weld_grind"

    @classmethod
    def _typed(cls, params, targets):
        return {**Exclude._typed(params, targets), "mode": str(params.get("mode") or "weld_grind")}


@dataclass(frozen=True)
class CutCellByEdgeExtrusion(JournalOp):
    """Cut a cell by an edge swept along a direction (towards a face, else the sweep direction)."""

    cell: Ref = Ref()
    edge: Ref = Ref()
    face: Ref | None = None
    direction: Vec3 | None = None

    @classmethod
    def _typed(cls, params, targets):
        t = [Ref.parse(x) for x in targets]
        return {
            "cell": t[0] if len(t) > 0 else Ref(),
            "edge": t[1] if len(t) > 1 else Ref(),
            "face": t[2] if len(t) > 2 else None,
            "direction": _vec(params.get("direction")),
        }


@dataclass(frozen=True)
class SkipCrevice(JournalOp):
    """Veto snaps at a spot (it stays non-conformal)."""

    locator: Vec3 | None = None

    @classmethod
    def _typed(cls, params, targets):
        return {"locator": _vec(params.get("locator"))}


@dataclass(frozen=True)
class FillCrevice(JournalOp):
    """Fill a V-crevice between two faces with weld material."""

    locator: Vec3 | None = None
    bodies: tuple[str, ...] = ()
    faces: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {
            "locator": _vec(params.get("locator")),
            "bodies": tuple(str(b) for b in params.get("bodies") or ()),
            "faces": _refs(params.get("faces")),
        }


@dataclass(frozen=True)
class RemovePartitionFace(JournalOp):
    """Suppress the cut that made a partition face."""

    locator: Vec3 | None = None
    normal: Vec3 | None = None
    cells: tuple[Any, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {
            "locator": _vec(params.get("locator")),
            "normal": _vec(params.get("normal")),
            "cells": tuple(params.get("cells") or ()),
        }


@dataclass(frozen=True)
class MergeCells(JournalOp):
    """Merge cells: every listed internal face is removed."""

    cells: tuple[Ref, ...] = ()
    faces: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {"cells": _refs(params.get("cells")), "faces": _refs(params.get("faces"))}


@dataclass(frozen=True)
class PlaneCut(JournalOp):
    """``partition_cells_by_plane``: whole-cell plane cuts of the listed cells."""

    method: str | None = None
    point: Vec3 | None = None
    normal: Vec3 | None = None
    points: tuple[Vec3, ...] = ()
    cells: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        pts = params.get("points") if isinstance(params.get("points"), (list, tuple)) else ()
        return {
            "method": _str(params.get("method")),
            "point": _vec(params.get("point")),
            "normal": _vec(params.get("normal")),
            "points": tuple(p for p in (_vec(x) for x in pts) if p is not None),
            "cells": _refs(params.get("cells")),
        }


@dataclass(frozen=True)
class MakeCoplanar(JournalOp):
    """Make the target faces exactly coplanar with the control face (fill and/or cut)."""

    mode: str | None = None
    control: Ref = Ref()
    faces: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {
            "mode": _str(params.get("mode")),
            "control": Ref.parse(params.get("control")),
            "faces": _refs(params.get("targets")),
        }


@dataclass(frozen=True)
class ExtendFace(JournalOp):
    """Extend a face into cells and partition them with its plane (optionally mirrored)."""

    mode: str | None = None
    face: Ref = Ref()
    into: tuple[Ref, ...] = ()
    mirror_plane: str | None = None
    mirror_into: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        m = params.get("mirror") if isinstance(params.get("mirror"), Mapping) else {}
        plane = m.get("plane")
        return {
            "mode": _str(params.get("mode")),
            "face": Ref.parse(params.get("face")),
            "into": _refs(params.get("into")),
            "mirror_plane": _str(plane) if plane is not None else None,
            "mirror_into": _refs(m.get("into")),
        }


@dataclass(frozen=True)
class TrimByPlane(JournalOp):
    """Trim bodies at the control face's plane, discarding the side of the given cells."""

    control: Ref = Ref()
    bodies: tuple[str, ...] = ()
    remove_side: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        rs = params.get("remove_side") if isinstance(params.get("remove_side"), Mapping) else {}
        return {
            "control": Ref.parse(params.get("control")),
            "bodies": tuple(str(b) for b in params.get("bodies") or ()),
            "remove_side": _refs(rs.get("cells")),
        }


@dataclass(frozen=True)
class ProjectEdge(JournalOp):
    """Project a body's edge onto a plane along a direction (its faces extended to meet it)."""

    edge: Ref = Ref()
    onto: Ref = Ref()
    along: Ref = Ref()

    @classmethod
    def _typed(cls, params, targets):
        return {k: Ref.parse(params.get(k)) for k in ("edge", "onto", "along")}


@dataclass(frozen=True)
class ExtendAndFuse(JournalOp):
    """Extend a body's edge and fuse it with a partner edge, filling the crevice between them."""

    edge: Ref = Ref()
    partner: Ref = Ref()

    @classmethod
    def _typed(cls, params, targets):
        return {"edge": Ref.parse(params.get("edge")), "partner": Ref.parse(params.get("partner"))}


@dataclass(frozen=True)
class AlignEdge(JournalOp):
    """Align a body's edge with reference edges (the references stay)."""

    edge: Ref = Ref()
    to: tuple[Ref, ...] = ()

    @classmethod
    def _typed(cls, params, targets):
        return {"edge": Ref.parse(params.get("edge")), "to": _refs(params.get("to"))}


#: op kind -> typed class; other kinds parse as plain :class:`JournalOp`.
OP_TYPES: dict[str, type[JournalOp]] = {
    "exclude": Exclude,
    "fuse_bodies": FuseBodies,
    "cut_cell_by_edge_extrusion": CutCellByEdgeExtrusion,
    "skip_crevice": SkipCrevice,
    "fill_crevice": FillCrevice,
    "remove_partition_face": RemovePartitionFace,
    "merge_cells": MergeCells,
    "partition_cells_by_plane": PlaneCut,
    "make_coplanar": MakeCoplanar,
    "extend_face": ExtendFace,
    "trim_by_plane": TrimByPlane,
    "project_edge": ProjectEdge,
    "extend_and_fuse": ExtendAndFuse,
    "align_edge": AlignEdge,
}


# --- documents -------------------------------------------------------------------------------


@dataclass(frozen=True)
class JournalDocument:
    """One journal document: a feedback save, or a bare op list (``is_list``)."""

    name: str
    ops: tuple[JournalOp, ...] = ()
    schema: str | None = None
    run_id: str | None = None
    header: Mapping[str, Any] = field(default_factory=dict)
    is_list: bool = False

    @classmethod
    def parse(cls, name: str, doc: Any) -> JournalDocument:
        if isinstance(doc, list):
            return cls(name=name, ops=tuple(parse_op(o) for o in doc), is_list=True)
        if not isinstance(doc, Mapping):
            raise ValueError(f"{name}: not a journal document")
        ops = doc.get("journal") if isinstance(doc.get("journal"), list) else []
        header = {k: None if k == "journal" else copy.deepcopy(v) for k, v in doc.items()}  # (key order kept)
        return cls(
            name=name,
            ops=tuple(parse_op(o) for o in ops),
            schema=_str(doc.get("schema")),
            run_id=_str(doc.get("run_id")),
            header=header,
        )

    def to_dict(self) -> Any:
        ops = [o.to_dict() for o in self.ops]
        if self.is_list:
            return ops
        out = {k: ops if k == "journal" else copy.deepcopy(v) for k, v in self.header.items()}
        out.setdefault("journal", ops)
        return out


def parse_documents(docs: Sequence[tuple[str, Any]]) -> tuple[JournalDocument, ...]:
    return tuple(JournalDocument.parse(name, d) for name, d in docs)


# --- apply -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FaceRemoval:
    """A partition face to suppress (from ``remove_partition_face`` or one face of ``merge_cells``)."""

    feature: str | None
    locator: Vec3
    normal: Vec3 | None = None
    cells: tuple[Any, ...] = ()
    group: str | None = None


@dataclass(frozen=True)
class JournalRow:
    """Where one op went: ``status`` is ``queued`` (handed to ``stage``) or ``skipped`` (``why``)."""

    file: str
    feature: str | None
    op: str
    status: str
    stage: str | None = None
    why: str = ""


@dataclass(frozen=True)
class JournalPlan:
    """The enabled ops of all documents, sorted into what each stage consumes."""

    geom_ops: tuple[JournalOp, ...] = ()
    projections: tuple[JournalOp, ...] = ()
    cell_ops: tuple[JournalOp, ...] = ()
    plane_cuts: tuple[PlaneCut, ...] = ()
    vetoes: tuple[Veto, ...] = ()
    fills: tuple[Vec3, ...] = ()
    face_removals: tuple[FaceRemoval, ...] = ()
    settings: tuple[JournalOp, ...] = ()
    rows: tuple[JournalRow, ...] = ()

    def counts(self) -> dict[str, int]:
        return {f.name: len(getattr(self, f.name)) for f in fields(self)}


def apply_journal(docs: Sequence[tuple[str, Any]] | Sequence[JournalDocument]) -> JournalPlan:
    """Sort the ops of ``docs`` (in the given order) into a :class:`JournalPlan`."""
    parsed = [d if isinstance(d, JournalDocument) else JournalDocument.parse(*d) for d in docs]
    acc: dict[str, list] = {f.name: [] for f in fields(JournalPlan)}
    rows = acc["rows"]

    def row(doc, op, status, stage=None, why=""):
        rows.append(
            JournalRow(
                file=doc.name,
                feature=op.id if op else None,
                op=op.op if op else "",
                status=status,
                stage=stage,
                why=why,
            )
        )

    for doc in parsed:
        if not doc.is_list and doc.schema not in (None, FEEDBACK_SCHEMA):
            row(doc, None, "skipped", why=f"schema {doc.schema!r}")
            continue
        for op in doc.ops:
            if not op.enabled:
                row(doc, op, "skipped", why="disabled in the journal")
            elif op.op in GEOM_OP_KINDS:
                acc["geom_ops"].append(op)
                row(doc, op, "queued", "reconstruct")
            elif op.op in PROJECTION_KINDS:
                acc["projections"].append(op)
                row(doc, op, "queued", "reconstruct")
            elif op.op in CELL_OP_KINDS:
                acc["cell_ops"].append(op)
                row(doc, op, "queued", "cells")
            elif isinstance(op, SkipCrevice):
                if op.locator is None:
                    row(doc, op, "skipped", why="no locator")
                else:
                    acc["vetoes"].append(Veto(locator=op.locator))
                    row(doc, op, "queued", "reconstruct", f"snap at {list(op.locator)} vetoed")
            elif isinstance(op, FillCrevice):
                if op.locator is None:
                    row(doc, op, "skipped", why="no locator")
                else:
                    acc["fills"].append(op.locator)
                    row(doc, op, "queued", "partition")
            elif isinstance(op, RemovePartitionFace):
                if op.locator is None:
                    row(doc, op, "skipped", why="no locator")
                else:
                    acc["face_removals"].append(FaceRemoval(op.id, op.locator, op.normal, op.cells))
                    row(doc, op, "queued", "partition")
            elif isinstance(op, MergeCells):
                faces = [f for f in op.faces if f.locator is not None]
                cells = tuple(c.cell for c in op.cells)
                acc["face_removals"] += [FaceRemoval(op.id, f.locator, f.normal, cells, group=op.id) for f in faces]
                row(
                    doc,
                    op,
                    "queued" if faces else "skipped",
                    "partition" if faces else None,
                    "" if faces else "no face locators",
                )
            elif isinstance(op, PlaneCut):
                if op.point is None or op.normal is None:
                    row(doc, op, "skipped", why="needs a point and a normal")
                else:
                    acc["plane_cuts"].append(op)
                    row(doc, op, "queued", "partition")
            else:
                acc["settings"].append(op)
                row(doc, op, "skipped", "mesh", "a mesh-stage setting: the partition does not change for it")
    return JournalPlan(**{k: tuple(v) for k, v in acc.items()})


def latest_feedback(store: FeedStore, before: str | None = None) -> tuple[str | None, list[tuple[str, dict]]]:
    """(run id, [(name, document)]) of the newest run (before ``before``) that has journal documents."""
    runs = [r for r in store.journal_runs() if before is None or r < before]
    if not runs:
        return None, []
    rid = max(runs)
    return rid, store.read_journal(rid)


__all__ = [
    "FEEDBACK_SCHEMA",
    "GEOM_OP_KINDS",
    "PROJECTION_KINDS",
    "CELL_OP_KINDS",
    "OP_TYPES",
    "Ref",
    "JournalOp",
    "parse_op",
    "JournalDocument",
    "parse_documents",
    "FaceRemoval",
    "JournalRow",
    "JournalPlan",
    "apply_journal",
    "latest_feedback",
    *(c.__name__ for c in OP_TYPES.values()),
]
