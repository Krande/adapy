import xml.etree.ElementTree as ET
from itertools import chain
from typing import Iterable, List, Tuple

import numpy as np

from ada import Beam, BeamRevolve, BeamTapered, Direction, Node, Part, Section
from ada.api.beams import BeamCurved
from ada.api.beams.curved_axis import curved_axis_points, curved_end_axes
from ada.api.beams.justification import Justification
from ada.api.containers import Beams
from ada.cadit.gxml.read.read_materials import concept_material
from ada.cadit.gxml.read.read_sections import CONE_METADATA
from ada.cadit.gxml.stated_offset import (
    END_OFFSET,
    REPARAMETERIZED,
    StatedOffset,
    offsets_of,
)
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
    cones = cone_ends(name, seg_els, parent)
    for i, seg in enumerate(seg_els):
        cur_bm = seg_to_beam(name, seg, parent, prev_bm, zv, edge_curve_resolver=edge_curve_resolver, cone=cones.get(i))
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


def _file_axes_to_beam_axes(v, sec, x_backwards: bool = False) -> np.ndarray:
    """Local components ``(x, y, z)`` in the file's axes of a beam -> in the axes of the beam read from it, and the
    other way: a half turn about x where the section is stored turned round, a half turn about z where the file's
    local x runs from the beam's end 2 to its end 1 (``x_backwards``), no change elsewhere.

    The file's local axes are the beam's own ``local_system``, whichever way the flange of its section points. An
    offset in them is the place of the section's centroid."""
    v = np.asarray(v, dtype=float)
    if _stored_turned(sec):
        v = v * (1.0, -1.0, -1.0)
    return v * (-1.0, -1.0, 1.0) if x_backwards else v


def segments_along_beam(bm_el: ET.Element) -> list[ET.Element]:
    """The beam's straight and curved segments in their order along the beam, which is their ``index``. A file
    that does not number them all gives them in document order."""
    segs = [el for el in bm_el.iter() if el.tag in ("straight_segment", "curved_segment")]
    try:
        return sorted(segs, key=lambda el: int(el.attrib["index"]))
    except (KeyError, ValueError):
        return segs


def _guide_ends(seg: ET.Element) -> tuple[np.ndarray, np.ndarray]:
    pos = {p.attrib["end"]: np.asarray(xyz_to_floats(p), dtype=float) for p in seg.findall(".//position")}
    return pos["1"], pos["2"]


def _guide_length(seg: ET.Element) -> float:
    p1, p2 = _guide_ends(seg)
    return float(np.linalg.norm(p2 - p1))


def _on_one_line(points: list[np.ndarray]) -> bool:
    """Whether the points between the first and the last lie on the line between those two."""
    line = points[-1] - points[0]
    length = float(np.linalg.norm(line))
    if length <= 0.0:
        return False
    off_line = np.cross(np.asarray(points) - points[0], line / length)
    return float(np.linalg.norm(off_line, axis=1).max()) < 1e-4 * length


def _axis_length(bm: Beam) -> float:
    """The length of a segment's axis: along the curve where it has one."""
    if isinstance(bm, BeamRevolve):
        return float(bm.curve.radius) * float(np.deg2rad(bm.curve.angle))
    pts = curved_axis_points(bm)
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
    profile origin there. Then an angle, a T or a channel read with no offset states the zero curve offset to its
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

    ``segs`` are the beam's segments in their order along it, ``spans`` where each starts and ends as fractions
    of the whole length (by default from the segments' own lengths). The offsets are stated at the two ends of the
    whole beam and vary linearly with the length between them. That is the offset curve, and the offset at a
    segment's end is a point on it (all as in GeniE's meshes):

      - bare: the point at the same fraction of the length. Where the offsets have a component along the beam, every
        point between shifts along it in proportion.
      - in a wrapper (``reparameterized_beam_curve_offset``, ``curve_end_offset``): the point square off the
        offset curve from the joint, so nothing shifts along the curve between the ends. The ends of the whole beam
        have the stated offset with its component along the beam; only a ``curve_end_offset`` that does not keep it
        (``keep_axial_eccentricity_at_end1``/``end2``) has the point square off the curve there too.
      - segments on one line thus lie on the line of the same beam in one piece, whatever the wrapper.
      - in a wrapper on a beam that bends, a point is taken square off the beam and not off the offset curve. It
        is an approximation: GeniE's joints at an arc lie up to some centimetres from it.
      - local offsets are in the axes of the segment at that end, x along its curve if it is curved. GeniE's
        meshes of curved beams have the offset square to the curve at every node. Segments that meet without a
        kink thus meet with their offsets too; at a kink each keeps its own side.
      - the file's local x may run against the beam, from its end 2 to its end 1; x and y of a local offset do then too.
      - a segment of a beam that bends also keeps its stretch of the offset curve as the file states it
        (:class:`~ada.cadit.gxml.stated_offset.StatedOffset`): the offsets at its two ends do not say it.
    """

    def _parse_bool(attr_val: str | None) -> bool:
        if attr_val is None:
            return False
        v = attr_val.strip().lower()
        return v in ("true", "1", "yes")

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

    # The offset with its part along the beam holds at both ends, but where a ``curve_end_offset`` says not to keep it.
    keep1 = keep2 = True
    if container == "curve_end_offset":
        ceo = bm_el.find("curve_offset/curve_end_offset")
        keep1 = _parse_bool(ceo.attrib.get("keep_axial_eccentricity_at_end1"))
        keep2 = _parse_bool(ceo.attrib.get("keep_axial_eccentricity_at_end2"))

    seg_els = segments_along_beam(bm_el)
    if spans is None:
        spans = _spans([_axis_length(seg) for seg in segs], range(len(segs)))

    points = [_guide_ends(seg_els[0])[0], *(_guide_ends(el)[1] for el in seg_els)]
    start, end = points[0], points[-1]
    straight = not any(isinstance(seg, (BeamRevolve, BeamCurved)) for seg in segs) and _on_one_line(points)
    x_file = get_curve_orientation(bm_el)[0]
    x_backwards = x_file is not None and float(np.dot(x_file, end - start)) < 0.0

    def _to_global(offset: np.ndarray, seg: "Beam", axes: tuple | None) -> np.ndarray:
        if not use_local:
            return np.asarray(offset, dtype=float)
        o = _file_axes_to_beam_axes(offset, seg.section, x_backwards)
        x, y, up = (np.asarray(v, dtype=float) for v in axes or (seg.xvec, seg.yvec, seg.up))
        return x * o[0] + y * o[1] + up * o[2]

    def _eccentricity_at(s: float, seg: "Beam", axes: tuple | None) -> Direction:
        end1, end2 = _to_global(o1, seg, axes), _to_global(o2, seg, axes)
        offset = (1.0 - s) * end1 + s * end2
        as_stated = container is None or (s == 0.0 and keep1) or (s == 1.0 and keep2)
        if not as_stated:
            # the direction of the offset curve, or of the beam itself where it bends
            along = end + end2 - start - end1 if straight else np.asarray(axes[0] if axes else seg.xvec, dtype=float)
            length = float(np.linalg.norm(along))
            if length > 0.0:
                along = along / length
                offset = offset - np.dot(offset, along) * along
        return curve_offset_to_eccentricity_global(offset, seg)

    def _stretch(seg: "Beam", s1: float, s2: float, axes: tuple) -> StatedOffset:
        ends = [np.asarray(o, dtype=float) for o in (o1, o2)]
        if use_local:
            ends = [_file_axes_to_beam_axes(o, seg.section, x_backwards) for o in ends]
        at = [(1.0 - s) * ends[0] + s * ends[1] for s in (s1, s2)]
        whole = (s1 == 0.0, s2 == 1.0)
        taken = offsets_of(seg)
        wrapper = container
        if container == REPARAMETERIZED:
            # Within a segment GeniE varies the offset linearly between those at its two ends.
            for i in (0, 1):
                if not whole[i]:
                    own = np.array(axes[i] or (seg.xvec, seg.yvec, seg.up), dtype=float)
                    at[i] = own @ taken[i] if use_local else taken[i]
        elif container == END_OFFSET:
            # A joint has the point of the offset curve that is square off it: no part along the beam is kept.
            keep = (whole[0] and keep1, whole[1] and keep2)
            return StatedOffset(tuple(at[0]), tuple(at[1]), use_local, wrapper, keep, taken)
        return StatedOffset(tuple(at[0]), tuple(at[1]), use_local, wrapper, (True, True), taken)

    for seg, (s1, s2) in zip(segs, spans):
        if len(seg_els) > 1:
            _square_up(seg)
        axes1, axes2 = curved_end_axes(seg)
        seg.e1 = _eccentricity_at(s1, seg, axes1)
        seg.e2 = _eccentricity_at(s2, seg, axes2)
        seg.justification = Justification.CUSTOM
        if not straight:
            _stretch(seg, s1, s2, (axes1, axes2)).keep_on(seg)


def _curve_offset_add_local(bm: "Beam") -> np.ndarray:
    """
    This MUST match the 'add' logic in OffsetHelper.curve_offset_local().

    Returns add vector in BEAM LOCAL coordinates (x,y,z components).
    """
    sec = bm.section
    if sec.type == BaseTypes.CHANNEL:
        from ada.api.beams.justification import section_centroid_offset_local

        return section_centroid_offset_local(sec, strict=False)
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


def curve_offset_to_eccentricity_global(offset: np.ndarray, bm: "Beam") -> "Direction":
    """
    Convert Genie XML curve_offset (constant_offset / offset_end1), as a global vector, to beam eccentricity e
    (global vector too).

    In exporter / OffsetHelper.curve_offset_local():
        offset_local = -e_local + add_local
    Therefore:
        e_local = add_local - offset_local
    """
    from ada import Direction

    add_global = convert_offset_to_global_csys(_curve_offset_add_local(bm), bm)
    return Direction(*(add_global - np.asarray(offset, dtype=float)))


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
    to decide where on the offset curve the points between the beam's
    ends lie.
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


def _is_cone(sec: Section) -> bool:
    return CONE_METADATA in (sec.metadata or {})


def cone_ends(name: str, seg_els: list[ET.Element], parent: Part) -> dict[int, tuple[Section, Section]]:
    """The pipe sections at the two ends of every segment with a cone section, by the segment's place in
    ``seg_els``.

    GeniE states no size for a cone (all here as in its meshes): the outer diameter runs linearly from that of
    the pipe before it to that of the pipe after it, also over several cones in a row, and the wall is the same
    all along, ``w * thicker + (1 - w) * thinner`` of the two pipes' walls with ``w`` the cone's ``th_parameter``.
    A cone without a pipe on both sides has no entry."""
    secs = [parent.sections.get_by_name(seg.attrib["section_ref"]) for seg in seg_els]
    tubes = (Section.TYPES.TUBULAR, Section.TYPES.CIRCULAR)
    ends = {}
    i = 0
    while i < len(secs):
        if not _is_cone(secs[i]):
            i += 1
            continue
        first = i
        while i < len(secs) and _is_cone(secs[i]):
            i += 1
        if first == 0 or i == len(secs) or secs[first - 1].type not in tubes or secs[i].type not in tubes:
            logger.warning(f"Beam '{name}': a cone without a pipe on both sides of it has no size")
            continue
        before, after = secs[first - 1], secs[i]
        walls = sorted(sec.r if sec.type == Section.TYPES.CIRCULAR else sec.wt for sec in (before, after))
        along = np.cumsum([0.0, *(_guide_length(seg) for seg in seg_els[first:i])])
        radii = before.r + (after.r - before.r) * along / along[-1] if along[-1] > 0.0 else [before.r] * len(along)
        for k in range(first, i):
            w = float(secs[k].metadata[CONE_METADATA].get("th_parameter", 1.0))
            wall = w * walls[1] + (1.0 - w) * walls[0]
            ends[k] = tuple(_pipe(parent, float(r), wall) for r in radii[k - first : k - first + 2])
    return ends


def _pipe(parent: Part, r: float, wt: float) -> Section:
    """The part's pipe section of these dimensions, named by them: one for all the cones that end in it."""
    name = f"TUB{r * 1000:.6g}x{wt * 1000:.6g}"
    sec = parent.sections.name_map.get(name)
    return sec or parent.sections.add(Section(name, Section.TYPES.TUBULAR, sec_str=name, r=r, wt=wt, parent=parent))


def seg_to_beam(name: str, seg: ET.Element, parent: Part, prev_bm: Beam, zv, edge_curve_resolver=None, cone=None):
    """``cone``: the sections at the two ends of a segment with a cone section (:func:`cone_ends`)."""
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
        if _is_cone(sec) and prev_bm is not None:
            sec = prev_bm.section
    if cone is not None:
        sec = cone[0]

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
        if cone is not None and cone[0] is not cone[1]:
            bm = BeamTapered(name, n1, n2, sec=sec, tap=cone[1], mat=mat, parent=parent, metadata=metadata, up=up)
            cone[1].parent = parent  # the section is the part's, shared by every cone that ends in it
        else:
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
