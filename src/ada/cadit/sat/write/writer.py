from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING

from ada.base.types import GeomRepr
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.free_arcs import add_free_arcs, beam_curves, curved_beams
from ada.cadit.sat.write.sat_entities import SATEntity
from ada.cadit.sat.write.utils import IDGenerator
from ada.cadit.sat.write.write_plate import plate_to_sat_entities
from ada.config import logger

if TYPE_CHECKING:
    from ada import Assembly, Part, Plate
    from ada.api.plates import PlateCurved
    from ada.geom.surfaces import AdvancedFace

HEADER_STR = """2000 0 1 0
18 SESAM - gmGeometry 14 ACIS 33.0.1 NT 24 Tue Jan 17 20:39:08 2023
1000 9.9999999999999995e-07 1e-10
"""


def part_to_sat_writer(part: Part | Assembly, imprint: bool = True) -> SatWriter:
    """Build the ACIS SAT body for every :class:`~ada.Plate` under ``part``.

    Every plate face lives in ONE body / lump / shell, matching what Genie
    itself writes (verified against ``files/sat_files/flat_plate*_sesam_*.sat``).
    A shell records a single face pointer, so the remaining faces are reached by
    walking ``next_face`` — hence the chaining pass at the end.

    With ``imprint`` (the default) the plates are mutually split and welded by
    the CAD backend first, so touching plates share vertices and edges and a
    plate crossed by its neighbours resolves to several faces — the form Genie
    writes, and the one it otherwise has to reconstruct on import. Set it False
    for the unfused one-face-per-plate body (no CAD backend needed).

    A :class:`~ada.api.plates.PlateCurved` becomes a spline face (or a plane
    face with curved edges). The imprint splits *planar* outlines and has nothing
    to say about a B-spline patch, so beside one the flat plates are split
    against each other first and then welded to it by position.
    """
    from ada import Plate
    from ada.api.plates import PlateCurved

    # A Part read from a Genie concept XML carries the source body as a neutral
    # connectivity store. Exporting through it reproduces the source topology
    # exactly (1 lump, every shared edge present) — so beams resolve to real
    # named edges and Genie need not re-imprint. Falls through to the weld when
    # no store is attached (adapy-authored geometry, or import without the store).
    store = getattr(part, "_topology_store", None)
    if store is not None:
        from ada.cadit.sat.write.from_brep_part import part_store_to_sat_writer

        return part_store_to_sat_writer(part, store)

    sw = SatWriter(part)

    # Only plates become faces — Genie imports beams from the concept XML alone
    # and its own SAT carries no beam bodies. Beams still take part in the
    # imprint though (see _add_imprinted_plates).
    plates = list(part.get_all_physical_objects(by_type=Plate))
    curved = list(part.get_all_physical_objects(by_type=PlateCurved))
    arcs = curved_beams(part)
    if not plates and not curved and not arcs:
        # No faces means no body: a body/lump/shell with nothing in it is not a
        # meaningful ACIS record, and `is_empty` lets the caller drop the whole
        # <geometry> element (a model of straight beams simply has no SAT).
        return sw

    _, _, shell = sw.init_body(plates, curved)

    # A plate with booleans has its holes cut by the CAD backend and authored as inner loops,
    # which the planar imprint cannot carry (it takes outlines): such a plate goes the advanced
    # way, and the rest are welded to it, as beside a curved plate.
    cut = [pl for pl in plates if pl.booleans]
    if curved or cut or arcs:
        # A body has one topology, and the imprint can only build a planar one.
        # Where curved faces are present the flat plates join their weld
        # instead, so the two share vertices and edges where they meet — built
        # apart they leave a coincident copy of every shared corner, which ACIS
        # rejects as "duplicate vertex". They are still split against each other,
        # as they are without a curved plate: unsplit, two that meet partway
        # along an edge share none, and GeniE stops on it (ACIS 21013).
        _add_curved_plates(sw, curved, plates, imprint)
        if not sw.get_entities_by_type(se.Face) and not sw.get_entities_by_type(se.Wire):
            # Not one plate could be authored. A shell without a face is not a body:
            # GeniE stops on it with an access violation (ACIS 3015).
            sw.entities.clear()
            return sw
    elif plates:
        if imprint:
            _add_imprinted_plates(sw, plates)
        else:
            _add_plates_unfused(sw, plates)

    # Before the lumps are split off: every lump copies the body box.
    _cover_wires(sw)
    _assign_faces_to_shells(sw, shell)

    sw.renumber()
    return sw


def _cover_wires(sw: SatWriter) -> None:
    """Widen the body/lump/shell box over the beam wires the shell carries, and its faces' loops.

    The box starts as the plates' extent, but the imprint also hangs every beam whose
    axis lies on no plate off this shell as a wire. GeniE treats the boxes as a bound
    on what is inside: with the box short of a wire, a load it places by position
    (``footprint_point``, ``footprint_line``) never finds that beam. Measured with
    GeniE V9.2-01 on two beams at y=0 and y=1.5 beside a plate at y=3..4 (box
    ``0 3 0 4 4 0``): the point and line loads on the beams wrote no Sesam records at
    all, while a load naming the beam (``footprint_beam``) landed. Widening the three
    boxes to ``0 0 0 4 4 0`` and nothing else gives GeniE's own records and resultants
    (Fz -10000 N / My 500 N m, -4000 N, -8000 N); widening any one of them alone does not.
    """
    wires = sw.get_entities_by_type(se.Wire)
    # The plates' extent is their outlines' -- a curved plate's, its boundary nodes' -- and an
    # arc bulges past its ends: GeniE's swept arc reaches y = 0.5 where its nodes are at y = 0.
    # Every loop's box holds its arcs (``edge_box_points``), so the body's is widened over them
    # too; Abaqus/CAE trusts it (findAt at the apex found no face before).
    loops = sw.get_entities_by_type(se.Loop)
    if not (wires or loops) or sw.body is None:
        return

    import numpy as np

    from ada.cadit.sat.utils import make_ints_if_possible

    plates = [sw.bbox] if sw.get_entities_by_type(se.Face) else []
    boxes = np.asarray(plates + [w.bbox for w in wires] + [lp.bbox for lp in loops], dtype=float)
    sw.bbox = make_ints_if_possible([*boxes[:, :3].min(axis=0), *boxes[:, 3:].max(axis=0)])
    for entity in (sw.body, sw.lump, sw.shell):
        entity.bbox = list(sw.bbox)


def _face_components(faces: list[se.Face], wires: list[tuple[se.Wire, list[se.Edge]]] = ()) -> list[list]:
    """Group faces, and wires given with their edges, into the connected sets they form.

    Joined by a shared *vertex*, not merely a shared edge: Genie's own exports
    put two plates meeting at a single corner in one lump
    (``flat_plate_x2_sesam_10x10_shared_vertex.sat``) and two that touch nowhere
    in two (``..._offset_no_shared.sat``). A vertex is the weaker claim and the
    one that matches.
    """
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    # Keyed on where a vertex IS, not which object it is: the unfused path mints
    # a vertex per face, so two plates meeting at a corner hold distinct objects
    # at one position and would read as disconnected.
    faces_at_vertex: dict[tuple, list[se.Face]] = {}
    for face in faces:
        find(id(face))
        loop = face.loop
        while loop is not None:
            coedge = loop.coedge
            seen = set()
            while coedge is not None and id(coedge) not in seen:
                seen.add(id(coedge))
                edge = coedge.edge
                if edge is not None:
                    for vertex in (edge.vertex_start, edge.vertex_end):
                        if vertex is not None:
                            # same rounding as the weld's vertex identity: corners
                            # reached through separate reads disagree up to ~1e-5
                            key = tuple(round(float(c), 5) for c in vertex.point.point)
                            faces_at_vertex.setdefault(key, []).append(face)
                coedge = coedge.next_coedge
            loop = loop.next_loop
    for wire, edges in wires:
        find(id(wire))
        for vertex in {id(v): v for e in edges for v in (e.vertex_start, e.vertex_end)}.values():
            key = tuple(round(float(c), 5) for c in vertex.point.point)
            faces_at_vertex.setdefault(key, []).append(wire)

    for sharing in faces_at_vertex.values():
        for other in sharing[1:]:
            union(id(sharing[0]), id(other))

    # in the order of the first of each, faces before wires, so the layout is stable between runs
    grouped: dict[int, list] = {}
    for entity in [*faces, *(wire for wire, _ in wires)]:
        grouped.setdefault(find(id(entity)), []).append(entity)
    return list(grouped.values())


def _assign_faces_to_shells(sw: SatWriter, shell: se.Shell) -> None:
    """One lump and shell per connected set of faces and wires, as Genie writes them.

    A shell is a connected sheet, and ACIS says so — a shell holding faces that
    cannot be reached from one another fails verification with "entities in
    shell are not connected". A body carries the disjoint pieces as separate
    lumps instead, chained off the body: a hull export splits its 5470 faces
    into two lumps of 2910 and 2560.

    A beam that touches no plate is such a piece too: GeniE gives its wire a lump
    and a shell without a face. In the shell of a plate it does not touch, the
    body fails GeniE's geometry check.

    Within a shell the faces chain through ``next_face``, since a shell records
    only the first, and the wires through ``next_wire``.
    """
    faces = sw.get_entities_by_type(se.Face)

    edges_of_wire: dict[int, list[se.Edge]] = {}
    for coedge in sw.get_entities_by_type(se.CoEdge):
        if isinstance(coedge.loop, se.Wire):
            edges_of_wire.setdefault(id(coedge.loop), []).append(coedge.edge)
    wires = [(wire, edges_of_wire.get(id(wire), [])) for wire in sw.get_entities_by_type(se.Wire)]
    components = _face_components(faces, wires)
    lumps: list[se.Lump] = []
    for i, group in enumerate(components):
        if i == 0:
            lump, group_shell = sw.lump, shell
        else:
            lump = se.Lump(sw.id_generator.next_id(), None, sw.body, list(sw.bbox))
            group_shell = se.Shell(sw.id_generator.next_id(), None, lump, list(sw.bbox))
            lump.shell = group_shell
            sw.add_entity(lump)
            sw.add_entity(group_shell)
        group_faces = [entity for entity in group if isinstance(entity, se.Face)]
        group_wires = [entity for entity in group if isinstance(entity, se.Wire)]
        group_shell.face = group_faces[0] if group_faces else None
        group_shell.wire = group_wires[0] if group_wires else None
        for entity in group:
            entity.shell = group_shell
        for face, nxt in zip(group_faces, [*group_faces[1:], None]):
            face.next_face = nxt
        for wire, nxt in zip(group_wires, [*group_wires[1:], None]):
            wire.next_wire = nxt
        lumps.append(lump)

    for cur, nxt in zip(lumps, lumps[1:]):
        cur.next_lump = nxt
    sw.body.lump = lumps[0]

    if len(lumps) > 1:
        logger.info(f"sat-write: {len(faces)} faces and {len(wires)} wires form {len(lumps)} disconnected lumps")


def _add_plates_unfused(sw: SatWriter, plates: list[Plate]) -> None:
    """One independent face per plate — no shared topology."""
    for face_id, pl in enumerate(plates, start=1):
        face_name = f"FACE{face_id:08d}"
        sw.face_map[pl.guid] = [face_name]
        for entity in plate_to_sat_entities(pl, face_name, GeomRepr.SHELL, sw):
            sw.add_entity(entity)


def _add_curved_plates(
    sw: SatWriter, curved: list[PlateCurved], plates: list[Plate] = (), imprint_flat: bool = True
) -> None:
    """One face per plate, curved and flat alike, welded into one topology.

    Neighbouring faces share their vertices and edges rather than minting
    coincident copies — ACIS rejects those as "duplicate vertex" — and the
    coedges on each shared edge are joined into a partner ring. For that both
    sides have to hold the same edges: the flat plates are split against each
    other (``imprint_flat``), every plate along its beams, and last each edge at
    the corners other plates, and the ends beams, have on it (:mod:`~ada.cadit.sat.write.split_edges`).

    The curved plates go first: their edges carry the parameter range the file
    authored, and a flat plate's straight edge has none to contribute, so
    whichever builds an edge first decides its range. The other way round a
    shared edge would be written 0..length and every curved face on it would
    disagree.

    A plate whose geometry this writer cannot author is skipped and logged
    rather than dropped silently — it leaves no entry in ``face_map``, so the
    gxml writer falls back to its boundary polygon for that plate alone.
    """
    from ada.api.plates import PlateCurved
    from ada.cadit.sat.write.from_imprint import declare_vertices_joining_regions
    from ada.cadit.sat.write.imprint_faces import imprint_advanced_faces
    from ada.cadit.sat.write.inner_edges import LoneLine, add_inner_edges
    from ada.cadit.sat.write.split_edges import split_edges_at_corners
    from ada.cadit.sat.write.write_curved_plate import (
        TopologyWeld,
        UnsupportedCurvedFace,
        advanced_face_to_sat_entities,
        flat_plate_to_advanced_face,
        link_partner_rings,
        name_curved_beam_edges,
        name_imprinted_beam_edges,
        name_straight_beam_edges,
    )

    weld = TopologyWeld(sw.id_generator)
    face_id = len(sw.get_entities_by_type(se.Face)) + 1
    skipped: dict[str, list[str]] = {}

    # Build one AdvancedFace per plate. Curved plates carry the surface the file
    # authored; flat plates become a plane face. Curved go first so a shared edge
    # takes the curved face's parameter range (a straight edge has none).
    # A plate whose booleans cut it gives the faces the cut leaves (one with its holes as inner
    # loops, or several where the cut parts it), so the lists run per face, not per plate. A face
    # has more than one owner where flat plates lie on each other.
    ordered: list[list] = []
    afaces: list = []
    flat = [pl for pl in plates if not pl.booleans]
    split = _flat_plates_split(flat) if imprint_flat and len(flat) > 1 else None
    whole = [pl for pl in plates if pl.booleans or split is None]
    for pl in list(curved) + whole:
        faces = [None]
        try:
            if isinstance(pl, PlateCurved):
                faces = [pl.geom.geometry]
            elif pl.booleans:
                faces = _faces_after_booleans(pl)
            else:
                faces = [flat_plate_to_advanced_face(pl)]
        except UnsupportedCurvedFace as ex:
            skipped.setdefault(str(ex), []).append(pl.name)
        except Exception as ex:  # noqa: BLE001 - a bad face must not sink the whole write
            skipped.setdefault(f"advanced-face build: {ex}", []).append(pl.name)
        for af in faces:
            ordered.append([pl])
            afaces.append(af)
    for owners, af in split or ():
        ordered.append(owners)
        afaces.append(af)

    # Imprint the beam axes onto the faces: a stiffener lying on a plate splits it
    # along its axis, exactly as Genie's own export is split. Without this Genie
    # re-imprints on import and relinks a monolithic face edge (ACIS 21013). The
    # fuse is given only the faces that built; results are remapped back by plate.
    beams, beam_axes = _beam_axes(sw.part)
    # Imprint every plate whose face built. imprint_advanced_faces skips a
    # BRepCheck-invalid face rather than risk the General Fuse segfaulting on it,
    # so curved plates take part where they can and fall back to monolithic where
    # they can't.
    build_idx = [idx for idx in range(len(ordered)) if afaces[idx] is not None]
    build_faces = [afaces[idx] for idx in build_idx]
    imprint = imprint_advanced_faces(build_faces, beam_axes) if (beam_axes and build_faces) else None
    imp_map: dict[int, "list | None"] = {}
    if imprint is not None:
        for k, idx in enumerate(build_idx):
            imp_map[idx] = imprint.sub_faces[k]

    authored: list[tuple[list, object]] = []
    n_imprinted = 0
    for idx, owners in enumerate(ordered):
        subs = imp_map.get(idx)
        # Prefer the imprinted faces (they carry the beam-axis edges Genie needs
        # to imprint against without relinking); fall back to the original face
        # when the fuse could not produce a usable set for this plate.
        if subs:
            n_imprinted += len(subs) > 1
            authored += [(owners, sub) for sub in subs]
        elif afaces[idx] is not None:
            authored.append((owners, afaces[idx]))
    arcs = beam_curves(sw.part)
    beam_ends = [p for axis in beam_axes for p in (axis[0], axis[-1])] + [p for _, c in arcs for p in (c.start, c.end)]
    if imprint_flat:
        parts, left = add_inner_edges([af for _, af in authored], beam_ends, lines=[LoneLine.along(c) for _, c in arcs])
        _warn_not_connected(authored, left)
        authored = [(owners, part) for (owners, _), some in zip(authored, parts) for part in some]
        welded = [af for _, af in authored]
    else:
        welded = split_edges_at_corners([af for _, af in authored], beam_ends)

    def author(owners, face_geom) -> None:
        nonlocal face_id
        face_name = f"FACE{face_id:08d}"
        try:
            entities = advanced_face_to_sat_entities(face_geom, face_name, sw, weld)
        except UnsupportedCurvedFace as ex:
            skipped.setdefault(str(ex), []).extend(pl.name for pl in owners)
            return
        for entity in entities:
            sw.add_entity(entity)
        for pl in owners:
            sw.face_map.setdefault(pl.guid, []).append(face_name)
        face_id += 1

    for (owners, _), face_geom in zip(authored, welded):
        author(owners, face_geom)

    link_partner_rings(weld)
    # Name the edges each beam was imprinted into and point the beam's
    # <sat_reference> at them, so Genie reuses the edge instead of re-imprinting
    # the beam on import (which relinks a face edge and raises 21013). Falls back
    # to naming just the curved-beam arc edges when the imprint did not run.
    if imprint is not None:
        name_imprinted_beam_edges(sw, weld, beams, imprint.beam_edges)
    # Arc beams (BeamRevolve, BeamCurved) are not in the straight-beam imprint set; name the
    # curved-plate edge each of those lies on, as before.
    name_curved_beam_edges(sw, weld)
    # Most stiffeners lie on edges the weld already holds: Genie pre-splits its
    # panels along them and the reader hands those sub-faces back, so the edge
    # exists once the faces are welded — no imprint needed. Name each remaining
    # straight beam onto the existing welded edge(s) its axis coincides with.
    name_straight_beam_edges(sw, weld)
    add_free_arcs(sw, weld, arcs, beam_axes)
    for entity in weld.entities:
        sw.add_entity(entity)

    declare_vertices_joining_regions(sw)

    logger.info(
        f"sat-write: {face_id - 1} faces ({len(curved)} curved, {len(plates)} flat) share "
        f"{weld.n_vertices} vertices and {weld.n_edges} edges"
    )
    if skipped:
        total = sum(len(names) for names in skipped.values())
        most = sorted(skipped.items(), key=lambda item: -len(item[1]))[:3]
        detail = "; ".join(f"{reason} ({len(names)}: {_some(names)})" for reason, names in most)
        logger.warning(
            f"sat-write: {total} of {len(curved) + len(plates)} plates are not authored as SAT faces: {detail}"
        )


def _warn_not_connected(authored: list[tuple[list, object]], left: dict[int, set[int]]) -> None:
    """Name the plates whose face does not have the line another plate meets it on."""
    for i, others in left.items():
        plates = " / ".join(repr(pl.name) for pl in authored[i][0])
        meeting = sorted({pl.name for j in others for pl in authored[j][0]})
        what = "a B-spline plate" if hasattr(authored[i][1].face_surface, "control_points_list") else "the plate"
        logger.warning(
            f"sat-write: {what} {plates} is NOT CONNECTED to {_some(meeting)} on the line they meet inside it: "
            "no node is shared there and no load passes"
        )


def _some(names: list[str], n: int = 5) -> str:
    return ", ".join(repr(name) for name in names[:n]) + (", ..." if len(names) > n else "")


def _flat_plates_split(plates: list[Plate]) -> list[tuple[list[Plate], AdvancedFace]] | None:
    """The faces flat plates become where they meet and cross, each with the plates it is part of.

    The same split a model of flat plates alone gets (:func:`_add_imprinted_plates`), as advanced
    faces, so that they can be welded to the plates it cannot take. The beams are left to the
    imprint of the single faces. None where the backend fails on them: they go out whole then.
    """
    import ada
    from ada.cad import select_backend
    from ada.cadit.sat.write.write_plate import outline_ccw_about
    from ada.geom import curves as geo_cu
    from ada.geom import surfaces as geo_su

    outlines = [outline_ccw_about(*pl.outline_global()) for pl in plates]
    try:
        result = select_backend().imprint_planar_faces(outlines)
    except (RuntimeError, ValueError) as ex:  # NotImplementedError is a RuntimeError
        logger.warning(f"sat-write: {len(plates)} flat plates are not split against each other: {ex}")
        return None

    owners: dict[int, list[Plate]] = {}
    for pl, src in zip(plates, result.sources):
        for face_idx in src:
            owners.setdefault(face_idx, []).append(pl)
        if not src:
            logger.warning(f"sat-write: plate {pl.name!r} produced no face in the imprint and is not referenced")

    points = [ada.Point(*v) for v in result.vertices]

    def line_edge(edge_idx: int, forward: bool) -> geo_cu.OrientedEdge:
        e = result.edges[edge_idx]
        p, q = (points[e.start], points[e.end]) if forward else (points[e.end], points[e.start])
        line = geo_cu.Line(p, ada.Direction(*(float(b) - float(a) for a, b in zip(p, q))))
        return geo_cu.OrientedEdge(p, q, geo_cu.EdgeCurve(p, q, line, True), True)

    out = []
    for face_idx, f in enumerate(result.faces):
        if face_idx not in owners:
            continue
        bounds = [
            geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=[line_edge(*e) for e in loop]), orientation=True)
            for loop in f.loops
            if loop
        ]
        position = geo_su.Axis2Placement3D(
            location=ada.Point(*f.origin), axis=ada.Direction(*f.normal), ref_direction=ada.Direction(*f.ref_direction)
        )
        out.append((owners[face_idx], geo_su.AdvancedFace(bounds, geo_su.Plane(position=position), True)))
    return out


def _faces_after_booleans(pl) -> list:
    """The advanced faces a plate's booleans leave of it, or its whole outline -- said by name.

    Writing the outline alone used to be silent (Krande/adapy#410): the hole was simply not in
    the body. Where the cut cannot be stated exactly the plate still goes out whole, but the
    log says which plate lost which booleans and why.
    """
    from ada.cadit.sat.write.plate_booleans import (
        PlateBooleanNotAuthored,
        plate_faces_after_booleans,
    )
    from ada.cadit.sat.write.write_curved_plate import flat_plate_to_advanced_face

    try:
        return plate_faces_after_booleans(pl)
    except PlateBooleanNotAuthored as ex:
        logger.warning(f"sat-write: plate {pl.name!r} is written without its {len(pl.booleans)} boolean(s): {ex}")
        return [flat_plate_to_advanced_face(pl)]


def _add_imprinted_plates(sw: SatWriter, plates) -> None:
    """Imprint the plates against each other and the beams, then emit the topology."""
    from ada.cad import select_backend
    from ada.cadit.sat.write.from_imprint import imprint_to_sat_entities
    from ada.cadit.sat.write.inner_edges import add_inner_edges_to_imprint
    from ada.cadit.sat.write.write_plate import outline_ccw_about

    # Global coordinates (a plate inside a placed Part would otherwise be
    # imprinted at the wrong position), oriented counter-clockwise about the
    # plate's own normal: the backend derives each face's plane from the polygon
    # it is given, so feeding CurvePoly2d's raw (possibly clockwise) order would
    # flip every face normal away from the plate's declared one.
    outlines = [outline_ccw_about(*pl.outline_global()) for pl in plates]
    beams, curves = _beam_axes(sw.part)

    result = add_inner_edges_to_imprint(select_backend().imprint_planar_faces(outlines, imprint_curves=curves))

    entities, faces, edges = imprint_to_sat_entities(result, sw)
    for entity in entities:
        sw.add_entity(entity)

    for i, face in enumerate(faces, start=1):
        face.name.name = f"FACE{i:08d}"

    for pl, src in zip(plates, result.sources):
        sw.face_map[pl.guid] = [faces[i].name.name for i in src]
        if not src:
            logger.warning(f"sat-write: plate {pl.name!r} produced no face in the imprint and is not referenced")

    _name_beam_edges(sw, beams, edges, result.curve_sources)

    logger.info(
        f"sat-write: imprinted {len(plates)} plates against {len(curves)} beam axes -> "
        f"{len(faces)} faces, {sum(len(v) for v in sw.edge_map.values())} named edges"
    )


def _name_beam_edges(sw: SatWriter, beams, edges, curve_sources) -> None:
    """Name each beam's imprinted axis edges and record the beam -> EDGE map.

    Without this a beam's ``<sat_reference/>`` is empty and Genie rebuilds that
    beam's ACIS wire on import — on a large frame that dominates load time, far
    more than the plates do. Genie's own exports name every edge a beam resolves
    to and reference each one from the beam's ``<wire>``.
    """
    edge_name_of: dict[int, str] = {}
    unresolved = 0
    for beam, src in zip(beams, curve_sources or []):
        names = []
        for edge_idx in src:
            edge = edges[edge_idx]
            if edge.coedge is None:
                continue  # pruned: bounds no face, so it is not in the body
            name = edge_name_of.get(edge_idx)
            if name is None:
                name = f"EDGE{sw.edge_name_id:08d}"
                sw.edge_name_id += 1
                edge_name_of[edge_idx] = name
                attrib = se.StringAttribName(sw.id_generator.next_id(), name, edge)
                edge.attrib_name = attrib
                sw.add_entity(attrib)
            names.append(name)
        if names:
            sw.edge_map[beam.guid] = names
        else:
            unresolved += 1
    if unresolved:
        # A beam whose axis lies on no plate leaves no edge in the body (Genie
        # emits those as standalone `wire` bodies, which we do not author yet).
        logger.info(f"sat-write: {unresolved} beam(s) have no plate under their axis; left without a SAT edge")


@dataclass
class SatWriter:
    part: Part | Assembly
    entities: dict = field(default_factory=dict)

    header: str = HEADER_STR
    bbox: list[float] = field(default_factory=list)
    id_generator: IDGenerator = field(default_factory=IDGenerator)
    # plate guid -> the FACE names that plate resolves to. A plate maps to
    # several faces once the imprint pass splits it, so this is a list even
    # though the un-imprinted writer only ever puts one name in it.
    face_map: dict[str, list[str]] = field(default_factory=dict)
    # beam guid -> the EDGE names its axis resolves to (imprinted path only).
    # Empty for a beam whose axis lies on no plate.
    edge_map: dict[str, list[str]] = field(default_factory=dict)
    # guid of a swept beam -> for every leg of its path the two ends and the EDGE names.
    leg_edges: dict[str, list[tuple]] = field(default_factory=dict)

    body: se.Body = None
    lump: se.Lump = None
    shell: se.Shell = None

    edge_name_id: int = 1

    def init_body(self, plates: list[Plate], curved: list[PlateCurved]) -> tuple[se.Body, se.Lump, se.Shell]:
        """Create the single body/lump/shell that owns every face."""
        self.bbox = _plates_bbox(plates, curved)
        body = se.Body(self.id_generator.next_id(), None, list(self.bbox))
        lump = se.Lump(self.id_generator.next_id(), None, body, list(self.bbox))
        shell = se.Shell(self.id_generator.next_id(), None, lump, list(self.bbox))
        body.lump = lump
        lump.shell = shell
        self.body, self.lump, self.shell = body, lump, shell
        for entity in (body, lump, shell):
            self.add_entity(entity)
        return body, lump, shell

    @property
    def is_empty(self) -> bool:
        """No faces to embed — the caller should omit ``<geometry>`` entirely."""
        return not self.entities

    def add_entity(self, entity: SATEntity) -> None:
        self.entities[entity.id] = entity

    def renumber(self) -> None:
        """Re-index entities so body/lump/shell/face lead, then everything else.

        Record ids are positional, so only their relative order matters to ACIS;
        leading with the topology roots mirrors how Genie lays its files out and
        keeps diffs against the reference files readable.
        """
        first = list(
            chain(
                self.get_entities_by_type(se.Body),
                self.get_entities_by_type(se.Lump),
                self.get_entities_by_type(se.Shell),
                self.get_entities_by_type(se.Face),
            )
        )
        leading = {id(e) for e in first}
        rest = [e for e in self.entities.values() if id(e) not in leading]
        for new_id, entity in enumerate(chain(first, rest)):
            entity.id = new_id
        self.entities = {e.id: e for e in sorted(self.entities.values(), key=lambda x: x.id)}

    def write(self, file_path: str | pathlib.Path) -> None:
        with open(file_path, "w") as f:
            f.write(self.to_str())

    def to_str(self):
        sorted_values = sorted(self.entities.values(), key=lambda x: x.id)
        return self.header + "\n".join(entity.to_string() for entity in sorted_values) + "\nEnd-of-ACIS-data"

    def get_entities_by_type(self, by_type) -> list[SATEntity]:
        return list(filter(lambda x: type(x) is by_type, self.entities.values()))


def _beam_axes(part) -> tuple[list, list[list[tuple[float, float, float]]]]:
    """Every beam and its axis, as a 2-point polyline, to imprint onto the plates.

    Returned index-aligned so the imprint's ``curve_sources`` maps straight back
    to the beam that produced each edge.

    A stiffener lying on a plate splits it along its axis; a member merely
    crossing one drops a vertex on the boundary. This is where most of Genie's
    face count comes from — its own export splits a 3.9 m panel carrying
    stiffeners at 0.65 m spacing into 6 faces, one per bay.

    Positioned exactly as :func:`~ada.cadit.gxml.write.write_beams.add_segments`
    writes the beam's guide into the XML — full transform when the placement
    rotates, translation only otherwise — so the imprinted edge lands on the
    concept beam the ``<wire>`` will reference.
    """
    from ada import Beam

    beams, axes = [], []
    for bm in part.get_all_physical_objects(by_type=Beam):
        p1, p2 = bm.axis_global()
        a = tuple(float(c) for c in p1)
        b = tuple(float(c) for c in p2)
        if a != b:
            beams.append(bm)
            axes.append([a, b])
    return beams, axes


def _plates_bbox(plates: list[Plate], curved: list[PlateCurved]) -> list[float]:
    """[xmin, ymin, zmin, xmax, ymax, zmax] over every plate outline.

    The starting body/lump/shell box; :func:`_cover_wires` widens it over the beam
    wires once they exist. An empty plate set degenerates to a zero box rather than
    failing. A curved
    plate has no ``poly``, so it contributes its boundary nodes instead — the
    same loop-edge endpoints the face is built from.
    """
    import numpy as np

    from ada.cadit.sat.utils import make_ints_if_possible

    groups = [np.asarray(pl.poly.points3d, dtype=float) for pl in plates]
    groups += [np.asarray([n.p for n in pl.nodes], dtype=float) for pl in curved if pl.nodes]
    if not groups:
        return [0.0] * 6
    pts = np.concatenate(groups)
    return make_ints_if_possible([*np.min(pts, axis=0), *np.max(pts, axis=0)])
