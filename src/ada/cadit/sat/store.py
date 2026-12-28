from __future__ import annotations

import re
import traceback
from contextlib import closing
from typing import Iterable

import ada.geom.surfaces as geo_su
from ada.cadit.sat.bodies import iter_sat_bodies, open_sat_text
from ada.cadit.sat.exceptions import ACISReferenceDataError, ACISUnsupportedCurveType
from ada.cadit.sat.read.advanced_face import (
    create_advanced_face_from_sat,
    create_planar_face_from_sat,
)
from ada.cadit.sat.read.faces import PlateFactory
from ada.cadit.sat.read.sat_entities import AcisRecord
from ada.config import Config, logger
from ada.core.guid import create_guid
from ada.geom import Geometry
from ada.geom.inner_edges import loops_apart
from ada.visit.colors import Color, color_dict


class SatReader:
    """The bodies of a SAT file, as :func:`iter_sat_bodies` gives them."""

    def __init__(self, sat_file):
        self.sat_file = sat_file

    def __iter__(self) -> Iterable[tuple[str, list[str]]]:
        with open_sat_text(self.sat_file) as f:
            yield from iter_sat_bodies(f)


_BRACE = re.compile("[{}]")

#: How many records of a store stay split into their tokens. A face and all it refers to is some hundred records, but
#: neighbours that share its edges come much later: of a body of 958,000 records, 4,096 had 1.70 million splits done,
#: 16,384 had 1.61 and 65,536 had 1.21, for 40 MiB more than the first.
MAX_SPLIT_RECORDS = 65536


class SatStore:
    def __init__(self):
        self.sat_records: dict[int, AcisRecord] = dict()
        self._ref_store = None
        self._split: list[AcisRecord] = []  # the records holding their tokens, oldest first

    def keep_split(self, record: AcisRecord) -> None:
        """Told by a record that it has just been split: past the limit the older half gives its tokens up."""
        self._split.append(record)
        if len(self._split) > MAX_SPLIT_RECORDS:
            half = len(self._split) // 2
            for old in self._split[:half]:
                old.drop_chunks()
            del self._split[:half]

    def add(self, sat_object_data: str):
        record = AcisRecord.from_string(sat_object_data)
        record.sat_store = self
        self.sat_records[record.index] = record

    def get(self, sat_id: int | str) -> AcisRecord | None:
        if isinstance(sat_id, str):
            if sat_id.startswith("$"):
                sat_id = sat_id.replace("$", "")
            sat_id = int(sat_id)
        if sat_id == -1:
            return None
        return self.sat_records[sat_id]

    def get_name(self, sat_id: int | str) -> str:
        string_attrib_record = self.get(sat_id)
        if string_attrib_record is None:
            return ""
        if string_attrib_record.type.startswith("string"):
            return string_attrib_record.chunks[-2]
        elif string_attrib_record.type.startswith("position"):
            return self.get_name(string_attrib_record.chunks[4])
        elif string_attrib_record.type.startswith("rgb_color-st-attrib"):
            return self.get_name(string_attrib_record.chunks[4])
        elif string_attrib_record.type == "CachedPlaneAttribute-DNV-attrib":
            return self.get_name(string_attrib_record.chunks[5])
        else:
            raise NotImplementedError(f"Unknown reference type: {string_attrib_record.type}")

    def iter(self) -> Iterable[AcisRecord]:
        for sat_record in self.sat_records.values():
            yield sat_record

    def _create_ref_store(self):
        """Build the SAT subtype-reference table.

        Per the ACIS SAT Format v4.0 spec (Chapter 4 "Subtypes and
        References" + Chapter 9 example): subtype definitions are
        numbered sequentially starting at 0 as they appear in the save
        file. A subtype definition is any ``{ ... }`` pair that is
        *not* a back-reference (``{ ref n }``). **Nested subtypes get
        their own indices** — the example in Chapter 9 explicitly
        shows a ``surfintcur`` (#8) containing a nested ``exactsur``
        (#9) inside the same record.

        The previous implementation counted *records* with any braces
        (starting at 1) and assigned one index per record. That broke
        in two ways:

          * Off-by-one (started at 1 instead of 0).
          * Records with nested or multiple subtypes only contributed
            one index, so every reference past the first nested case
            in the file resolved to the wrong subtype.

        On large DNV/Genie-style models this mis-resolved thousands
        of ``ref N`` lookups onto neighbouring or completely unrelated
        records — the source of the "exppc surface peel landed on a
        different geometric region" symptom we tried to paper over
        with bbox-disjoint guards. Walking ``{`` / ``}`` brace pairs
        per spec resolves the same refs to the correct exactsurs.
        """
        from ada.cadit.sat.read.sat_entities import AcisSubType

        ref_store: dict[int, AcisSubType] = {}
        next_idx = 0
        for record in self.sat_records.values():
            s = record.get_as_string()
            i, n = 0, len(s)
            while (i := s.find("{", i)) >= 0:
                # Inspect what follows the brace: skip whitespace and
                # check for the ``ref`` keyword (back-reference, not a
                # new definition).
                j = i + 1
                while j < n and s[j] in " \t\n\r":
                    j += 1
                if s[j : j + 4] == "ref ":
                    # Skip past the closing brace of this reference.
                    end = s.find("}", j)
                    if end < 0:
                        break
                    i = end + 1
                    continue
                # New subtype definition. Find matching ``}`` while
                # respecting nested braces — those become further
                # subtype definitions on subsequent loop iterations.
                depth = 0
                for brace in _BRACE.finditer(s, i):
                    depth += 1 if brace.group() == "{" else -1
                    if depth == 0:
                        break
                if depth != 0:
                    # Unbalanced — bail on this record.
                    break
                inner = s[i + 1 : brace.start()].strip()
                # AcisSubType.from_string expects a trailing ``}``;
                # historic ``get_sub_type_str`` produces ``<content> }``.
                ref_store[next_idx] = AcisSubType.from_string(inner + " }", record)
                next_idx += 1
                # Step into the subtype so nested definitions get
                # registered with their own (later) indices.
                i += 1

        return ref_store

    def get_ref(self, ref_id):
        if self._ref_store is None:
            self._ref_store = self._create_ref_store()

        if isinstance(ref_id, str):
            if ref_id.startswith("$"):
                ref_id = ref_id.replace("$", "")
            ref_id = int(ref_id)

        return self._ref_store[ref_id]


class SatReaderFactory:
    """Reads the ACIS bodies of a SAT file, each into a :class:`SatStore` of its own (:attr:`sat_stores`): record
    numbers restart in every body, so one store keyed on them would let a later body overwrite an earlier one's
    records. Faces, plates and names are taken from all of them."""

    def __init__(self, sat_file):
        self.sat_file = sat_file
        #: Whatever must live as long as the file is needed, such as the owner of a temporary one.
        self.keeps_file: object | None = None
        self.sat_stores: list[SatStore] = []
        self._plate_factories: list[PlateFactory] = []
        self._loaded = False
        self.header = ""
        self.headers: list[str] = []
        self.failed_faces = []
        # name (``EDGE00001234``) -> edge AcisRecord, built lazily. A curved
        # beam's XML guide carries only its two endpoints; the arc it swept
        # lives solely in the named ACIS edge, so resolving the name is the only
        # way to recover a curved beam instead of a straight chord.
        self._edge_name_map: dict[str, AcisRecord] | None = None
        # name (``FACE00001234``) -> face AcisRecord, same lazy pattern. A plate
        # under a sense-flag local system has no stated normal — its normal IS
        # the face's — so resolving the name is how the reader orients it.
        self._face_name_map: dict[str, AcisRecord] | None = None

    @property
    def sat_store(self) -> SatStore:
        """The first body's store (an empty one before loading or for a file without a body). A file of several
        bodies has one store each: :attr:`sat_stores`."""
        return self.sat_stores[0] if self.sat_stores else SatStore()

    @property
    def plate_factory(self) -> PlateFactory:
        self._ensure_loaded()
        return self._plate_factories[0] if self._plate_factories else PlateFactory(SatStore())

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load_sat_data_from_file()

    def iter_records(self) -> Iterable[AcisRecord]:
        """Every record of every body (each record's ``sat_store`` is its body's)."""
        self._ensure_loaded()
        for store in self.sat_stores:
            yield from store.iter()

    def _named(self, record_type: str) -> dict[str, AcisRecord]:
        name_map: dict[str, AcisRecord] = {}
        for rec in self.iter_records():
            if rec.type != record_type:
                continue
            try:
                nm = rec.get_name()
            except Exception:  # noqa: BLE001 - a malformed name attr is not this record's problem
                nm = ""
            if nm:
                name_map[nm] = rec
        return name_map

    def get_named_edge_curve(self, edge_name: str):
        """The geometry of a named SAT edge, or ``None``.

        Returns an :class:`ada.geom.curves.Circle` / ``Ellipse`` for an
        ``ellipse-curve`` edge (what a Genie curved beam's axis becomes), a
        :class:`ada.geom.curves.Line` for a ``straight-curve`` one, and a
        :class:`ada.geom.curves.BSplineCurveWithKnots` for an ``intcurve-curve``
        (spline-arc) axis so the caller can carry it as a :class:`BeamCurved`
        instead of collapsing the arc to its chord.
        """
        from ada.cadit.sat.read.bsplinecurves import create_bspline_curve_from_sat
        from ada.cadit.sat.read.curves import create_line_from_sat, get_ellipse_curve

        if self._edge_name_map is None:
            self._edge_name_map = self._named("edge")

        edge_rec = self._edge_name_map.get(edge_name)
        if edge_rec is None:
            return None
        # Edge record layout: ``-id edge $attrib -1 -1 $-1 $vstart t $vend t
        # $coedge $curve ...`` — the curve pointer sits at index 11.
        curve_rec = edge_rec.sat_store.get(edge_rec.chunks[11])
        if curve_rec is None:
            return None
        try:
            if curve_rec.type == "ellipse-curve":
                return get_ellipse_curve(curve_rec)
            if curve_rec.type == "straight-curve":
                return create_line_from_sat(curve_rec)
            if curve_rec.type == "intcurve-curve":
                return create_bspline_curve_from_sat(curve_rec)
        except Exception as e:  # noqa: BLE001 - a malformed record must not abort the whole read
            logger.debug(f"Failed reading curve of named edge {edge_name!r}: {e}")
        return None

    def get_named_face_normal(self, face_ref: str) -> tuple[float, float, float] | None:
        """The outward normal of a named PLANAR face, or ``None``.

        A plate whose ``local_system`` is a sense flag has no stated normal — its
        normal is the face's, optionally flipped by the flag. For a plane face
        that normal is stated in the record: the plane-surface's normal composed
        with the face record's forward/reversed sense. A spline face returns
        ``None`` (those plates go out as ``curved_shell`` and carry the flag
        itself, so no vector is needed).
        """
        face_rec = self.named_faces().get(face_ref)
        if face_rec is None:
            return None
        surf_rec = face_rec.sat_store.get(face_rec.chunks[10])
        if surf_rec is None or surf_rec.type != "plane-surface":
            return None
        try:
            normal = tuple(float(x) for x in surf_rec.chunks[9:12])
        except (ValueError, IndexError):
            return None
        sense = face_rec.chunks[11] if len(face_rec.chunks) > 11 else "forward"
        if sense == "reversed":
            normal = tuple(-c for c in normal)
        return normal

    def load_sat_data_from_file(self):
        """Read every body of the file into its own store (again, from scratch, when called twice)."""
        self.sat_stores, self._plate_factories, self.headers = [], [], []
        self._edge_name_map = self._face_name_map = None
        # Closed here, not when the iterator goes: an error holds on to that, and Windows deletes no open file.
        with closing(iter(SatReader(self.sat_file))) as bodies:
            for header, records in bodies:
                store = SatStore()
                for sat_object_str in records:
                    store.add(sat_object_str)
                self.sat_stores.append(store)
                self._plate_factories.append(PlateFactory(store))
                self.headers.append(header)
        # an empty SAT file has no header and no records
        self.header = self.headers[0] if self.headers else None
        self._loaded = True

    def release(self) -> None:
        """Let go of all that was read; the file is read again if anything more is asked for. The records and their
        store refer to each other, so without this they stay in memory after the factory is gone, until the garbage
        collector's next full pass."""
        for store in self.sat_stores:
            store.sat_records, store._ref_store, store._split = {}, None, []
        self.sat_stores, self._plate_factories = [], []
        self._edge_name_map = self._face_name_map = None
        self._loaded = False

    def iter_faces(self) -> Iterable[AcisRecord]:
        for sat_record in self.iter_records():
            if sat_record.type == "face":
                yield sat_record

    def face_has_curved_edge(self, face_record: AcisRecord) -> bool:
        """Does any of the face's edges run on something other than a line?

        A planar face is only a polygon if its edges are straight. A flat plate
        bounded by a b-spline or an arc cannot be carried by ``ada.Plate``, whose
        outline is a point list — the edge would survive as a polyline, which
        silently changes the plate's area and stops it sharing an edge with the
        curved neighbour it was cut against.

        An edge the face runs there and back is not of its boundary: another plate stands there.
        """
        store = face_record.sat_store
        curves = (store.get(edge.chunks[11]) for loop in self._boundary_loops(face_record) for edge in loop)
        return any(curve is not None and curve.type != "straight-curve" for curve in curves)

    def face_has_hole(self, face_record: AcisRecord) -> bool:
        """Does the face carry more than one loop that bounds something?

        A face with a hole is not a polygon either, whatever its edges: ``ada.Plate`` holds one
        outline, and the flat path reads the periphery alone, so the hole would vanish without a
        word. A loop counts when one of its edges names a curve -- GeniE also writes loops of a
        single curve-less edge, a vertex embedded in the face (4 of 889 faces in a 250-plate
        workspace), which bound nothing. Nor does one that runs its edges there and back, where
        another plate stands on this one; taken for a hole, it made a curved plate of a flat one.
        """
        loops = self._boundary_loops(face_record)
        return sum(any(edge.chunks[11] not in ("$-1", "") for edge in loop) for loop in loops) > 1

    @staticmethod
    def _boundary_loops(face_record: AcisRecord) -> list[list[AcisRecord]]:
        """The edge records of each loop that bounds the flat face, without the edges inside it.

        Walks loop -> coedge ring -> edge. Chunk indices are the record body offset by the leading id
        and type tokens.
        """
        store = face_record.sat_store
        loops = []
        loop, seen_loops = store.get(face_record.chunks[7]), set()
        while loop is not None and loop.type == "loop" and id(loop) not in seen_loops:
            seen_loops.add(id(loop))
            edges = []
            coedge, seen = store.get(loop.chunks[7]), set()
            while coedge is not None and coedge.type == "coedge" and id(coedge) not in seen:
                seen.add(id(coedge))
                edge = store.get(coedge.chunks[9])
                if edge is not None and edge.type == "edge":
                    edges.append(edge)
                coedge = store.get(coedge.chunks[6])
            loops += [[edges[i] for i in apart] for apart in loops_apart([id(edge) for edge in edges])]
            loop = store.get(loop.chunks[6])
        return loops

    def _plate_factory_of(self, record: AcisRecord) -> PlateFactory:
        """The plate factory of ``record``'s body."""
        if len(self._plate_factories) == 1:
            return self._plate_factories[0]
        by_store = {id(st): pf for st, pf in zip(self.sat_stores, self._plate_factories)}
        return by_store[id(record.sat_store)]

    def named_faces(self) -> dict[str, AcisRecord]:
        """The face records of every body, by their name."""
        if self._face_name_map is None:
            self._face_name_map = self._named("face")
        return self._face_name_map

    def iter_flat_plates(
        self, faces: Iterable[AcisRecord] | None = None
    ) -> Iterable[tuple[str, list[tuple[float, float, float]], list]]:
        """The faces that make a flat plate: of ``faces``, or of every body."""
        for face_record in self.iter_faces() if faces is None else faces:
            yield from self._flat_plate(face_record)

    def _flat_plate(self, face_record: AcisRecord) -> tuple:
        """The face's flat plate, or nothing."""
        # todo: add support for face_bound (create_planar_face_from_sat)
        pl = self._plate_factory_of(face_record).get_face_name_and_points(face_record)
        return () if pl is None else (pl,)

    def iter_advanced_faces(
        self, faces: Iterable[AcisRecord] | None = None
    ) -> Iterable[tuple[AcisRecord, geo_su.AdvancedFace]]:
        """The faces a flat polygon does not hold, as advanced faces: of ``faces``, or of every body."""
        conf = Config()
        # Aggregate failure stats per call. Counts and a small set of
        # example face names per (exception_type, message_head) are kept
        # so the caller can surface a single summary log at the end of
        # iteration instead of one debug-line per face (which gets
        # buried — historically the user perception was "everything
        # converted fine" while >50% of spline-surface faces silently
        # fell back to flat polygons).
        attempted = 0
        succeeded = 0
        # key: (exc_type_name, short_message) → (count, [example names])
        fail_stats: dict[tuple[str, str], tuple[int, list[str]]] = {}

        def _record_failure(name: str, e: BaseException) -> None:
            short = str(e).split(". ")[0][:80]
            key = (type(e).__name__, short)
            cnt, examples = fail_stats.get(key, (0, []))
            if len(examples) < 5:
                examples = examples + [name]
            fail_stats[key] = (cnt + 1, examples)

        # When ``gxml.curved_fallback_via_fill`` is on, surface-peel
        # failures fall through to a wire-only ``WireFilledFace`` —
        # OCC's BRepOffsetAPI_MakeFilling builds a smooth surface from
        # the boundary edges. The wire data (loop's coedges + 3D
        # BSpline edge curves) is independent of the surface peel, so
        # it's available even when ``get_face_surface`` raises. This
        # eliminates the rotated-flat fallback for the ~2700 plates
        # whose ACIS spline-surface records use the
        # ``{ ref → exppc → ... }`` procedural form we don't synthesise.
        use_fill = Config().gxml_curved_fallback_via_fill

        def _try_wire_filled(face_record):
            """Build a WireFilledFace from the loop's coedges. Returns
            None on any failure — caller treats that as "fallback path
            also failed, log + skip" rather than re-raising. The bounds
            extraction is the same primitive ``create_advanced_face_from_sat``
            uses, so any wire that succeeds for a *successful* face also
            succeeds here."""
            try:
                from ada.cadit.sat.read.advanced_face import get_face_bound

                bounds = get_face_bound(face_record)
                if not bounds:
                    return None
                # the filling interpolates its boundary: the outer loop only, as it always was
                return geo_su.WireFilledFace(bounds=bounds[:1])
            except Exception as ex:
                logger.debug("WireFilledFace fallback failed: %s", ex)
                return None

        try:
            for face_record in self.iter_faces() if faces is None else faces:
                face_surface = face_record.sat_store.get(face_record.chunks[10])
                if face_surface.type == "plane-surface":
                    # A flat face is not necessarily a polygon. Take it as an
                    # advanced face when any edge is curved, so the boundary
                    # survives as the curves it is, or when it has a hole;
                    # leave a straight-edged single-loop one to the flat path, where ada.Plate
                    # represents it exactly and more cheaply.
                    if not (self.face_has_curved_edge(face_record) or self.face_has_hole(face_record)):
                        continue
                elif face_surface.type not in ("spline-surface", "cone-surface"):
                    # A cone-surface is how GeniE writes a cylindrical shell. It used to
                    # be skipped here and so read as the flat polygon of its corners: a
                    # quarter cylinder of radius 1 and height 2 came back as a 2.83 m2
                    # flat plate instead of a 3.14 m2 shell.
                    continue
                attempted += 1
                try:
                    advanced = create_advanced_face_from_sat(face_record)
                except (ACISReferenceDataError, ACISUnsupportedCurveType) as e:
                    name = face_record.get_name()
                    _record_failure(name, e)
                    err_msg = f"Unable to create face record {name}. Fallback to flat Plate due to: {e}"
                    if conf.general_add_trace_to_exception:
                        err_msg += f"\n{traceback.format_exc()}"
                    logger.debug(err_msg)
                    if Config().sat_import_raise_exception_on_failed_advanced_face:
                        raise e
                    if use_fill:
                        wff = _try_wire_filled(face_record)
                        if wff is not None:
                            succeeded += 1
                            yield face_record, wff
                    continue
                except BaseException as e:  # Let's catch ALL other exceptions here for now
                    name = face_record.get_name()
                    _record_failure(name, e)
                    err_msg = f"Unable to create face record {name}. Fallback to flat Plate due to: {e}"
                    if conf.general_add_trace_to_exception:
                        err_msg += f"\n{traceback.format_exc()}"
                    logger.debug(err_msg)
                    if Config().sat_import_raise_exception_on_failed_advanced_face:
                        raise e
                    if use_fill:
                        wff = _try_wire_filled(face_record)
                        if wff is not None:
                            succeeded += 1
                            yield face_record, wff
                    continue
                succeeded += 1
                yield face_record, advanced
        finally:
            # Persist + log even if the consumer aborts iteration early.
            self.advanced_face_stats = {
                "attempted": attempted,
                "succeeded": succeeded,
                "failed": attempted - succeeded,
                "by_reason": {
                    f"{etype}: {msg}": (cnt, examples) for (etype, msg), (cnt, examples) in fail_stats.items()
                },
            }
            failed = attempted - succeeded
            if attempted > 0 and failed > 0:
                pct = 100.0 * failed / attempted
                top_lines = []
                for (etype, msg), (cnt, examples) in sorted(fail_stats.items(), key=lambda kv: -kv[1][0])[:5]:
                    sample = ", ".join(examples[:3])
                    top_lines.append(f"    [{etype}] {msg} — {cnt} faces (e.g. {sample})")
                top_str = "\n".join(top_lines) if top_lines else ""
                logger.warning(
                    "SAT advanced-face conversion: %d/%d (%.1f%%) failed and fell "
                    "back to flat polygons. Top failure modes:\n%s",
                    failed,
                    attempted,
                    pct,
                    top_str,
                )

    def read_flat_and_curved(
        self, faces: Iterable[AcisRecord] | None = None
    ) -> tuple[list[tuple], dict[str, Geometry]]:
        """All of :meth:`iter_flat_plates` and, by name, of :meth:`iter_curved_face`, of ``faces`` or of every body. Each face is read both ways
        before the next: the two walk the same loops, edges and points, which one pass after the other would have
        split anew."""
        flat = []

        def read_flat_first():
            for face_record in self.iter_faces() if faces is None else faces:
                flat.extend(self._flat_plate(face_record))
                yield face_record

        curved = dict(self.iter_curved_face(read_flat_first()))
        return flat, curved

    def iter_curved_face(self, faces: Iterable[AcisRecord] | None = None) -> Iterable[tuple[str, Geometry]]:
        for i, (record, advanced_face) in enumerate(self.iter_advanced_faces(faces)):
            if advanced_face is None:
                continue
            face_name = record.get_name()
            yield face_name, Geometry(create_guid(), advanced_face, Color(*color_dict["light-gray"]))

    def iter_all_faces(self) -> Iterable[tuple[AcisRecord, geo_su.SURFACE_GEOM_TYPES]]:
        conf = Config()
        failed_faces = []
        for face_record in self.iter_faces():
            name = face_record.get_name()
            face_surface = face_record.sat_store.get(face_record.chunks[10])
            if face_surface.type == "spline-surface":
                try:
                    yield face_record, create_advanced_face_from_sat(face_record)
                except (ACISReferenceDataError, ACISUnsupportedCurveType) as e:
                    err_msg = f"Unable to create face record {name}. Fallback to flat Plate due to: {e}"
                    if conf.general_add_trace_to_exception:
                        trace_msg = traceback.format_exc()
                        err_msg += f"\n{trace_msg}"
                    logger.debug(err_msg)
                    failed_faces.append(name)
                    if Config().sat_import_raise_exception_on_failed_advanced_face:
                        raise e
            elif face_surface.type == "plane-surface":
                try:
                    yield face_record, create_planar_face_from_sat(face_record)
                except (ACISReferenceDataError, ACISUnsupportedCurveType) as e:
                    err_msg = f"Unable to create face record {name}. Fallback to flat Plate due to: {e}"
                    if conf.general_add_trace_to_exception:
                        trace_msg = traceback.format_exc()
                        err_msg += f"\n{trace_msg}"
                    logger.debug(err_msg)
                    failed_faces.append(name)
                    if Config().sat_import_raise_exception_on_failed_advanced_face:
                        raise e
            else:
                raise NotImplementedError(f"Unsupported face type: {face_surface.type}")

        self.failed_faces = failed_faces
