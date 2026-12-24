import xml.etree.ElementTree as ET
from itertools import chain
from typing import Iterable, List, Tuple

import numpy as np

from ada import Beam, BeamRevolve, Direction, Node, Part
from ada.api.beams import BeamCurved
from ada.api.beams.justification import Justification
from ada.api.containers import Beams
from ada.cadit.gxml.read.read_materials import concept_material
from ada.config import logger
from ada.core.exceptions import VectorNormalizeError
from ada.sections.categories import BaseTypes


def get_beams(xml_root: ET.Element, parent: Part) -> Beams:
    from .read_hinges import get_hinges

    all_beams = xml_root.findall(".//straight_beam") + xml_root.findall(".//curved_beam")
    hinges = get_hinges(xml_root)
    return Beams(chain.from_iterable([el_to_beam(bm_el, parent, hinges=hinges) for bm_el in all_beams]), parent)


def el_to_beam(bm_el: ET.Element, parent: Part, edge_curve_resolver=None, hinges=None) -> List[Beam]:
    """``hinges``: the file's hinge library (``read_hinges.get_hinges``), for the beam's end hinges."""
    from .read_hinges import apply_end_hinges

    name = bm_el.attrib["name"]
    xv, yv, zv = get_curve_orientation(bm_el)
    segs = []
    seg_els = segments_along_beam(bm_el)
    lengths = []  # of every segment in the file, also one that gives no beam: it is still a stretch of the axis
    kept = []
    prev_bm = None
    for i, seg in enumerate(seg_els):
        cur_bm = seg_to_beam(name, seg, parent, prev_bm, zv, edge_curve_resolver=edge_curve_resolver)
        if cur_bm is None:
            lengths.append(_guide_length(seg))
            continue

        lengths.append(_axis_length(cur_bm) if len(seg_els) > 1 else 1.0)
        kept.append(i)
        prev_bm = cur_bm
        segs += [cur_bm]

    if len(segs) > 0:
        apply_offsets_and_alignments(name, bm_el, segs, _spans(lengths, kept))
        keep_no_offset_on_centroid(segs)
        apply_end_hinges(bm_el, segs, hinges)
    else:
        logger.warning(f"No segments found for beam {name}")

    return segs


def _stored_turned(sec) -> bool:
    """Whether the section is stored turned round from the file: a T with its flange down. It is stored flange up
    (``read_sections.unsymm_isec``), and its beams get the file's local z negated as their up, so their local y
    is negated too."""
    return bool(sec is not None and sec.metadata and sec.metadata.get("gxml_flange_down"))


def _file_axes_to_beam_axes(v, sec) -> np.ndarray:
    """Local components ``(x, y, z)`` in the file's axes of a beam -> in the axes of the beam read from it, and the
    other way: the same half turn about x where the section is stored turned round, no change elsewhere.

    The file's local axes are the beam's own ``local_system``, whichever way the flange of its section points. An
    offset in them is the place of the section's centroid."""
    v = np.asarray(v, dtype=float)
    return v * (1.0, -1.0, -1.0) if _stored_turned(sec) else v


def segments_along_beam(bm_el: ET.Element) -> list[ET.Element]:
    """The beam's straight and curved segments in their order along the beam, which is their ``index``. A file
    that does not number them all gives them in document order."""
    segs = [el for el in bm_el.iter() if el.tag in ("straight_segment", "curved_segment")]
    try:
        return sorted(segs, key=lambda el: int(el.attrib["index"]))
    except (KeyError, ValueError):
        return segs


def _guide_length(seg: ET.Element) -> float:
    pos = {p.attrib["end"]: np.asarray(xyz_to_floats(p), dtype=float) for p in seg.findall(".//position")}
    return float(np.linalg.norm(pos["2"] - pos["1"]))


def _curved_axis_points(bm: Beam) -> np.ndarray | None:
    """The axis of a :class:`BeamCurved` as points from its first node to its second, or None where its curve
    does not run between them (a segment on several edges carries the first edge's curve only)."""
    try:
        pts = np.asarray(bm.curve3d.sample(1001), dtype=float)
    except ValueError:
        return None
    d1, d2 = (np.linalg.norm(pts - np.asarray(n.p, dtype=float), axis=1) for n in (bm.n1, bm.n2))
    i1, i2 = int(np.argmin(d1)), int(np.argmin(d2))
    chord = float(np.linalg.norm(np.asarray(bm.n2.p, dtype=float) - np.asarray(bm.n1.p, dtype=float)))
    if abs(i2 - i1) < 2 or max(d1[i1], d2[i2]) > 1e-2 * chord:
        return None
    return pts[i1 : i2 + 1] if i1 < i2 else pts[i2 : i1 + 1][::-1]


def _axis_length(bm: Beam) -> float:
    """The length of a segment's axis: along the curve where it has one."""
    if isinstance(bm, BeamRevolve):
        return float(bm.curve.radius) * float(np.deg2rad(bm.curve.angle))
    pts = _curved_axis_points(bm) if isinstance(bm, BeamCurved) else None
    if pts is not None:
        return float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
    return float(np.linalg.norm(np.asarray(bm.n2.p, dtype=float) - np.asarray(bm.n1.p, dtype=float)))


def _spans(lengths: list[float], kept: Iterable[int]) -> list[tuple[float, float]]:
    """Where the ``kept`` ones of consecutive segments start and end, as fractions of the whole length."""
    total = sum(lengths)
    if total <= 0.0:
        return [(0.0, 1.0) for _ in kept]
    ends = [0.0, *np.cumsum(lengths) / total]
    ends[-1] = 1.0
    return [(float(ends[i]), float(ends[i + 1])) for i in kept]


def _end_axes(bm: Beam) -> tuple[tuple | None, tuple | None]:
    """The local axes ``(x, y, up)`` at each end of a curved segment, x along the curve there. None is the
    beam's own axes: a straight segment, or a curve whose direction is not known."""
    if isinstance(bm, BeamRevolve):
        axis, origin = (np.asarray(v, dtype=float) for v in (bm.curve.rot_axis, bm.curve.rot_origin))
        tangents = [np.cross(axis, np.asarray(p, dtype=float) - origin) for p in (bm.curve.p1, bm.curve.p2)]
    elif isinstance(bm, BeamCurved) and (pts := _curved_axis_points(bm)) is not None:
        # one-sided second-order differences
        tangents = [4 * pts[1] - 3 * pts[0] - pts[2], 3 * pts[-1] - 4 * pts[-2] + pts[-3]]
    else:
        return None, None

    out = []
    for t in tangents:
        x = t / np.linalg.norm(t)
        y = np.cross(np.asarray(bm.up, dtype=float), x)
        n = np.linalg.norm(y)
        out.append((x, y / n, np.cross(x, y / n)) if n > 1e-6 else None)
    return out[0], out[1]


def _square_up(bm: Beam) -> None:
    """Make a segment's up square to its axis. The beam states one up for all its segments; on one that points
    elsewhere it leans along the axis, and an offset along it would move the segment along itself too."""
    if abs(float(np.dot(bm.xvec, bm.up))) < 1e-6:
        return
    up = np.cross(np.asarray(bm.xvec, dtype=float), np.asarray(bm.yvec, dtype=float))
    n = float(np.linalg.norm(up))
    if n > 1e-6:
        bm.up = Direction(*(up / n))


def keep_no_offset_on_centroid(segs: list["Beam"]) -> None:
    """A GeniE beam with no curve offset has its section centroid on its node line. So does an adapy beam
    that states none -- unless ``Config().geom_beam_no_offset_reference`` is ``"origin"``, which puts the
    profile origin there. Then an angle or a T read with no offset states the zero curve offset to its
    centroid as numbers (``e = centroid shift``: ``curve_offset_local`` is then ``-e + shift = 0``), so it
    stays where GeniE has it."""
    from ada.api.beams.justification import (
        beam_no_offset_reference,
        section_centroid_offset_local,
    )

    if beam_no_offset_reference() != "origin":
        return
    for seg in segs:
        if type(seg) is not Beam or seg.offset_helper.has_offset_intent():
            continue  # a straight beam's offset only: a curved segment has no curve offset to hold it
        shift = section_centroid_offset_local(seg.section, strict=False)
        if not np.any(shift):
            continue
        e = np.asarray(convert_offset_to_global_csys(shift, seg), dtype=float)
        seg.e1 = Direction(*e)
        seg.e2 = Direction(*e)
        seg.justification = Justification.CUSTOM


def apply_offsets_and_alignments(
    name: str, bm_el: ET.Element, segs: list["Beam"], spans: list[tuple[float, float]] | None = None
):
    """
    Import rule:
      - aligned_curve_offset: semantic only (justification), no numeric e1/e2
      - constant/linear curve_offset: numeric -> materialize into e1/e2 (eccentricity)
      - curve_end_offset.keep_axial_eccentricity_at_end1/end2:
          controls whether the AXIAL component of the numeric offset is applied at that end.

    ``segs`` are the beam's segments in their order along it, ``spans`` where each starts and ends as fractions
    of the whole length (by default from the segments' own lengths). The offsets are stated at the two ends of the
    whole beam and vary linearly with the length between them, so each segment gets the values at its own ends:

      - segments on one line lie where the same beam in one piece lies. The axial component is dropped at the
        beam's ends before interpolating; where an end keeps it, the points between shift along the axis in
        proportion, as every point of the one piece does.
      - local offsets are in the axes of the segment at that end, x along its curve if it is curved. GeniE's
        meshes of curved beams have the offset square to the curve at every node. Segments that meet without a
        kink thus meet with their offsets too; at a kink each keeps its own side.
      - a beam of one curved segment is read in the axes of its chord.
    """

    def _parse_bool(attr_val: str | None) -> bool:
        if attr_val is None:
            return False
        v = attr_val.strip().lower()
        return v in ("true", "1", "yes")

    def _remove_axial_component(offset: np.ndarray, xvec, use_local: bool) -> np.ndarray:
        """
        Remove the component along the beam axis (local x).
        - if use_local: just zero the local-x component
        - if global: subtract projection onto the axis (xvec)
        """
        o = np.asarray(offset, dtype=float).copy()

        if use_local:
            o[0] = 0.0
            return o

        x = np.asarray(xvec, dtype=float)
        n = np.linalg.norm(x)
        if n <= 0.0:
            return o
        xhat = x / n
        return o - np.dot(o, xhat) * xhat

    # ---- aligned (flush) ----
    aligned_el = bm_el.find("curve_offset/aligned_curve_offset")
    if aligned_el is not None:
        alignment_str = aligned_el.attrib.get("alignment")  # flush_top/flush_bottom/no_flush

        for seg in segs:
            # When the section was re-encoded from a Genie inverted T
            # (flange-down → adapy flange-up storage + flipped
            # bm.up), Genie's "flush_top" referred to the section's
            # ORIGINAL top edge — the web tip on an inverted T. In
            # adapy's flange-up storage that edge sits at -h/2, i.e.
            # FLUSH_BOTTOM. Swap the justification so OffsetHelper
            # produces the right eccentricity vector.
            flange_down = _stored_turned(seg.section)
            effective = alignment_str
            if flange_down:
                if alignment_str == "flush_top":
                    effective = "flush_bottom"
                elif alignment_str == "flush_bottom":
                    effective = "flush_top"

            if effective == "flush_top":
                seg.justification = Justification.FLUSH_TOP
            elif effective == "flush_bottom":
                seg.justification = Justification.FLUSH_BOTTOM
            else:
                seg.justification = Justification.NA

            if seg.metadata is None:
                seg.metadata = {}
            # OffsetHelper.curve_offset_local() reads this metadata
            # key and overrides ``seg.justification`` with its
            # interpretation, so the value we store has to be the
            # SWAPPED one — otherwise the swap above gets undone
            # the next time eccentricity is computed.
            seg.metadata["aligned_curve_offset_alignment"] = effective
            if flange_down and effective != alignment_str:
                # Remember what Genie said so a later writer can
                # un-swap on export.
                seg.metadata["gxml_aligned_curve_offset_alignment_original"] = alignment_str

        return

    # ---- explicit numeric curve offsets ----
    o1, o2, use_local, container = get_offsets(bm_el)
    if o1 is None and o2 is None:
        return

    # If one of them is missing, treat as constant
    if o1 is None and o2 is not None:
        o1 = np.asarray(o2, dtype=float)
    if o2 is None and o1 is not None:
        o2 = np.asarray(o1, dtype=float)

    # ---- Axial-component handling ----
    # Two Genie containers wrap numeric curve offsets:
    #   * ``curve_end_offset`` — carries explicit
    #     ``keep_axial_eccentricity_at_end{1,2}`` flags (Bm3/Bm4
    #     fixture). Default flag value is False = strip axial.
    #   * ``reparameterized_beam_curve_offset`` — re-parameterises
    #     the rendered wire; the axial component is NOT supposed to
    #     stretch the beam through e1/e2. Audit #5256 carries 280
    #     stiffener beams (T-sections) with non-zero axial offsets
    #     that previously extended them past their landing wall.
    #     No keep-axial flags here, so always strip.
    #
    # When the offsets land bare under ``<curve_offset>`` (no wrapper),
    # keep the axial component — that's the legacy direct-eccentricity
    # case the original implementation already handled.
    keep1 = True
    keep2 = True
    ceo = bm_el.find("curve_offset/curve_end_offset")
    if ceo is not None:
        keep1 = _parse_bool(ceo.attrib.get("keep_axial_eccentricity_at_end1"))
        keep2 = _parse_bool(ceo.attrib.get("keep_axial_eccentricity_at_end2"))
    elif container == "reparameterized_beam_curve_offset":
        keep1 = False
        keep2 = False

    in_one_piece = len(segments_along_beam(bm_el)) == 1
    if spans is None:
        spans = _spans([_axis_length(seg) for seg in segs], range(len(segs)))

    def _eccentricity_at(s: float, seg: "Beam", axes: tuple | None) -> Direction:
        xvec = seg.xvec if axes is None else axes[0]
        end1 = o1 if keep1 else _remove_axial_component(o1, xvec, use_local)
        end2 = o2 if keep2 else _remove_axial_component(o2, xvec, use_local)
        # Convert curve_offset -> eccentricity e (inverse of exporter convention)
        return curve_offset_to_eccentricity_global((1.0 - s) * end1 + s * end2, seg, use_local, axes)

    for seg, (s1, s2) in zip(segs, spans):
        axes1 = axes2 = None
        if not in_one_piece:
            _square_up(seg)
            axes1, axes2 = _end_axes(seg)
        seg.e1 = _eccentricity_at(s1, seg, axes1)
        seg.e2 = _eccentricity_at(s2, seg, axes2)
        seg.justification = Justification.CUSTOM


def _curve_offset_add_local(bm: "Beam") -> np.ndarray:
    """
    This MUST match the 'add' logic in OffsetHelper.curve_offset_local().

    Returns add vector in BEAM LOCAL coordinates (x,y,z components).
    """
    sec = bm.section
    p = sec.properties

    # default
    dy = 0.0
    dz = 0.0

    # These are the only special cases you currently have in OffsetHelper.curve_offset_local()
    if sec.type == BaseTypes.ANGULAR:
        # OffsetHelper uses: dz = Cgz - h
        cgz = float(getattr(p, "Cgz", 0.0) or 0.0)
        h = float(sec.h)
        dz = cgz - h

    elif sec.type == BaseTypes.TPROFILE:
        # OffsetHelper uses: dz = Cgz - h/2
        cgz = float(getattr(p, "Cgz", 0.0) or 0.0)
        h = float(sec.h)
        # Also for a T stored turned round: this is in the beam's
        # axes, which are turned with the section.
        dz = cgz - h / 2.0

    return np.array([0.0, dy, dz], dtype=float)


def curve_offset_to_eccentricity_global(
    offset: np.ndarray, bm: "Beam", use_local: bool, axes: tuple | None = None
) -> "Direction":
    """
    Convert Genie XML curve_offset (constant_offset / offset_end1) to beam eccentricity e (global vector).

    In exporter / OffsetHelper.curve_offset_local():
        offset_local = -e_local + add_local
    Therefore:
        e_local = add_local - offset_local

    If use_local=True: offset is in the local axes of the file (x,y,z components), which are the beam's own except
    where its section is stored turned round (``_file_axes_to_beam_axes``).
    If use_local=False: offset is already a global vector and must be treated in global coordinates.
    ``axes`` are the beam's axes (x, y, up) at the place of the offset where they are not those of ``bm`` itself:
    at an end of a curved segment.
    """
    from ada import Direction

    offset = np.asarray(offset, dtype=float)
    add_local = _curve_offset_add_local(bm)

    if use_local:
        offset = _file_axes_to_beam_axes(offset, bm.section)

    if use_local and axes is not None:
        offset = axes[0] * offset[0] + axes[1] * offset[1] + axes[2] * offset[2]
        use_local = False

    if use_local:
        # offset is local components
        e_local = add_local - offset
        e_global = convert_offset_to_global_csys(e_local, bm)  # uses bm.xvec/yvec/up
        return Direction(*e_global)

    # offset is already global
    # convert add_local to global, then subtract
    add_global = convert_offset_to_global_csys(add_local, bm)
    e_global = add_global - offset
    return Direction(*e_global)


def get_offsets(
    bm_el: ET.Element,
) -> tuple[np.ndarray | None, np.ndarray | None, bool, str | None]:
    """
    Reads curve offset definitions from Genie XML.

    Returns:
      (end1_o, end2_o, use_local, container)

    end1_o/end2_o are np.ndarray([x,y,z]) or None; use_local indicates
    whether the offsets are expressed in the beam's local coordinate
    system. ``container`` names the immediate child of ``<curve_offset>``
    that wraps the numeric offset nodes (``curve_end_offset``,
    ``reparameterized_beam_curve_offset``) — or None when the numeric
    offsets sit bare under ``<curve_offset>``. Callers use ``container``
    to decide whether to default-strip the axial component before
    converting to eccentricity.
    """

    def _parse_bool(attr_val: str | None) -> bool:
        if attr_val is None:
            return False
        v = attr_val.strip().lower()
        return v in ("true", "1", "yes")

    def _get_xyz(el: ET.Element | None) -> np.ndarray | None:
        if el is None:
            return None
        # expects attributes x,y,z (as Genie exports)
        return np.array(xyz_to_floats(el), dtype=float)

    curve_offset_el = bm_el.find("curve_offset")
    if curve_offset_el is None:
        return None, None, False, None

    # Genie can wrap numeric offsets in:
    # curve_offset/curve_end_offset/curve_offset/<constant_curve_offset|linear_varying_curve_offset>
    # curve_offset/reparameterized_beam_curve_offset/curve_offset/<…>
    offsets_root = curve_offset_el
    container: str | None = None
    for tag in ("curve_end_offset", "reparameterized_beam_curve_offset"):
        wrap = curve_offset_el.find(tag)
        if wrap is not None:
            container = tag
            inner = wrap.find("curve_offset")
            offsets_root = inner if inner is not None else wrap
            break

    # Direct numeric nodes under offsets_root
    constant_offset = offsets_root.find("constant_curve_offset")
    linear_offset = offsets_root.find("linear_varying_curve_offset")

    # Fallback search anywhere below offsets_root (handles older/alternate layouts)
    if constant_offset is None:
        constant_offset = offsets_root.find(".//constant_curve_offset")
    if linear_offset is None:
        linear_offset = offsets_root.find(".//linear_varying_curve_offset")

    end1_o = None
    end2_o = None
    use_local = False

    if constant_offset is not None:
        use_local = _parse_bool(constant_offset.attrib.get("use_local_system"))
        v = _get_xyz(constant_offset.find("constant_offset"))
        end1_o = v
        end2_o = v

    elif linear_offset is not None:
        use_local = _parse_bool(linear_offset.attrib.get("use_local_system"))
        end1_o = _get_xyz(linear_offset.find("offset_end1"))
        end2_o = _get_xyz(linear_offset.find("offset_end2"))

    else:
        # last-resort legacy patterns
        end1 = offsets_root.find(".//offset_end1")
        end2 = offsets_root.find(".//offset_end2")
        end1_o = _get_xyz(end1)
        end2_o = _get_xyz(end2)

        # try to respect any use_local_system we can find
        if offsets_root is not None:
            use_local = _parse_bool(offsets_root.attrib.get("use_local_system"))
        if not use_local and curve_offset_el is not None:
            use_local = _parse_bool(curve_offset_el.attrib.get("use_local_system"))

    return end1_o, end2_o, use_local, container


def convert_offset_to_global_csys(o: np.ndarray, bm: Beam):
    xv = bm.xvec
    yv = bm.yvec
    zv = bm.up
    return xv * o[0] + yv * o[1] + zv * o[2]


def seg_to_beam(name: str, seg: ET.Element, parent: Part, prev_bm: Beam, zv, edge_curve_resolver=None):
    metadata = dict()

    index = seg.attrib["index"]
    sec = parent.sections.get_by_name(seg.attrib["section_ref"])
    mat = concept_material(parent, "straight_segment", name, seg.attrib.get("material_ref"))
    if mat is None:
        return None
    mdf = seg.attrib.get("mass_density_factor_ref", None)
    if mdf is not None:
        metadata["mass_density_factor_ref"] = mdf

    pos = {p.attrib["end"]: xyz_to_floats(p) for p in seg.findall(".//position")}
    if "reinforcement_ref" in seg.attrib.keys():
        metadata["reinforced"] = True

    if index != "1":
        name += f"_E{index}"
        if "cone" in seg.attrib["section_ref"].lower():
            sec = prev_bm.section

    # Genie expresses inverted T-sections (flange-down) as
    # ``unsymmetrical_i_section`` with a degenerate top flange. The
    # section reader re-encodes those into adapy's flange-up TPROFILE
    # convention and tags them; here we flip the beam up-vector so
    # the rendered flange ends up at the bottom again, matching the
    # original Genie geometry.
    up = zv
    if _stored_turned(sec):
        up = tuple(-v for v in zv)

    # A curved segment references the ACIS edge its axis swept. When that edge
    # is a (resolvable) circular arc, keep the curvature as a BeamRevolve rather
    # than collapsing it to the straight chord between the two guide endpoints.
    if seg.tag == "curved_segment" and edge_curve_resolver is not None:
        revolve = _curved_seg_to_beam_revolve(name, seg, sec, mat, parent, metadata, up, pos, edge_curve_resolver)
        if revolve is not None:
            return revolve
        # Not a circular arc — a spline arc. Keep the analytical curve (the exact
        # ACIS intcurve) as a BeamCurved rather than collapsing it to the chord.
        curved = _curved_seg_to_beam_curved(name, seg, sec, mat, parent, metadata, up, pos, edge_curve_resolver)
        if curved is not None:
            return curved

    n1 = parent.nodes.add(Node(pos_to_floats(pos["1"])))
    n2 = parent.nodes.add(Node(pos_to_floats(pos["2"])))

    try:
        bm = Beam(name, n1, n2, sec=sec, mat=mat, parent=parent, metadata=metadata, up=up)
    except VectorNormalizeError:
        logger.warning(f"Beam '{name}' has coincident nodes. Will skip for now")
        return None

    return bm


def _curved_seg_to_beam_curved(name, seg, sec, mat, parent, metadata, up, pos, edge_curve_resolver):
    """Build a :class:`BeamCurved` for a curved segment whose SAT edge is a spline
    arc (an ``intcurve``). Returns ``None`` (caller falls back to a straight chord)
    when there is no ``sat_reference`` edge or the edge resolves to no spline curve.
    """
    from ada.geom import curves as geo_cu

    edge_el = seg.find(".//sat_reference/edge")
    if edge_el is None:
        return None
    edge_ref = edge_el.attrib.get("edge_ref")
    if not edge_ref:
        return None

    curve = edge_curve_resolver(edge_ref)
    if not isinstance(curve, (geo_cu.BSplineCurveWithKnots, geo_cu.RationalBSplineCurveWithKnots)):
        return None

    from ada.api.beams import BeamCurved

    n1 = parent.nodes.add(Node(pos_to_floats(pos["1"])))
    n2 = parent.nodes.add(Node(pos_to_floats(pos["2"])))
    try:
        return BeamCurved(name, n1, n2, curve, sec, up=up, mat=mat, parent=parent, metadata=metadata)
    except Exception as e:  # noqa: BLE001 - never let one bad arc abort the whole import
        logger.warning(f"Curved beam '{name}': failed to build BeamCurved ({e}); using straight chord")
        return None


def _curved_seg_to_beam_revolve(name, seg, sec, mat, parent, metadata, up, pos, edge_curve_resolver):
    """Build a :class:`BeamRevolve` for a curved segment whose SAT edge is an arc.

    Returns ``None`` (so the caller falls back to a straight chord) when there is
    no ``sat_reference`` edge, the edge is unresolved, the curve is not a circle/
    ellipse, or the arc is degenerate.
    """
    from ada.geom import curves as geo_cu

    edge_el = seg.find(".//sat_reference/edge")
    if edge_el is None:
        return None
    edge_ref = edge_el.attrib.get("edge_ref")
    if not edge_ref:
        return None

    curve = edge_curve_resolver(edge_ref)
    if not isinstance(curve, (geo_cu.Circle, geo_cu.Ellipse)):
        return None

    p1 = pos_to_floats(pos["1"])
    p2 = pos_to_floats(pos["2"])
    center = list(curve.position.location)
    axis = list(curve.position.axis)
    radius = float(curve.radius) if isinstance(curve, geo_cu.Circle) else float(curve.semi_axis1)

    rev_curve = _curve_revolve_from_arc(p1, p2, center, axis, radius)
    if rev_curve is None:
        return None

    from ada import BeamRevolve

    try:
        return BeamRevolve(name, rev_curve, sec, up=up, mat=mat, parent=parent, metadata=metadata)
    except Exception as e:  # noqa: BLE001 - never let one bad arc abort the whole import
        logger.warning(f"Curved beam '{name}': failed to build BeamRevolve ({e}); using straight chord")
        return None


def _curve_revolve_from_arc(p1, p2, center, axis, radius):
    """A :class:`~ada.api.curves.CurveRevolve` seated exactly on the SAT arc.

    ``center``/``axis``/``radius`` come straight from the ACIS ellipse-curve, so
    the arc is reproduced rather than re-fitted from three points. The rotation
    axis is oriented so the right-handed sweep from ``p1`` to ``p2`` is positive,
    which is what :meth:`BeamRevolve.solid_geom` revolves.
    """
    import math

    from ada import Direction, Placement, Point
    from ada.api.curves import CurveRevolve

    a = np.asarray(center, dtype=float)
    ax = np.asarray(axis, dtype=float)
    n = float(np.linalg.norm(ax))
    if n < 1e-12:
        return None
    ax = ax / n

    v1 = np.asarray(p1, dtype=float) - a
    v2 = np.asarray(p2, dtype=float) - a
    sin_a = float(np.dot(np.cross(v1, v2), ax))
    cos_a = float(np.dot(v1, v2))
    ang = math.atan2(sin_a, cos_a)  # signed sweep about ax, (-pi, pi]
    if abs(ang) < 1e-9:
        return None
    if ang < 0:  # orient axis so p1 -> p2 is a positive (right-handed) sweep
        ax = -ax
        ang = -ang

    xvec1 = a - np.asarray(p1, dtype=float)
    if float(np.linalg.norm(xvec1)) < 1e-12:
        return None

    curve = CurveRevolve(
        Point(*p1),
        Point(*p2),
        radius=float(radius),
        rot_axis=Direction(*ax),
        rot_origin=Point(*a),
        angle=float(np.rad2deg(ang)),
    )
    # The (rot_origin + angle) form skips the constructor branches that seat the
    # profile frame, so set it here the way the radius branch would.
    place = Placement(Point(*p1), xdir=Direction(*xvec1).get_normalized(), zdir=Direction(*ax))
    curve._profile_normal = place.xdir
    curve._profile_perpendicular = place.ydir
    return curve


def xyz_to_floats(p: ET.Element) -> Tuple[float]:
    return tuple(pos_to_floats([p.attrib["x"], p.attrib["y"], p.attrib["z"]]))


def pos_to_floats(pos):
    return [float(x) for x in pos]


def get_curve_orientation(root: ET.Element) -> tuple:
    def to_floats(v):
        return float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])

    zv = None
    yv = None
    xv = None
    lsys = root.find("./curve_orientation/customizable_curve_orientation/orientation/local_system")
    if lsys is not None:
        xvec = lsys.find("./xvector")
        yvec = lsys.find("./yvector")
        zvec = lsys.find("./zvector")
        xv = to_floats(xvec)
        yv = to_floats(yvec)
        zv = to_floats(zvec)
    else:
        lsys = root.find("./local_system")
        for vec in lsys.findall("./vector"):
            direction = vec.attrib.get("dir")
            if direction == "z":
                zv = to_floats(vec)
            elif direction == "y":
                yv = to_floats(vec)
            elif direction == "x":
                xv = to_floats(vec)

    if zv is None:
        raise ValueError("Z or Y vector must be set")

    return xv, yv, zv
