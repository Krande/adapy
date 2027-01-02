from __future__ import annotations

import traceback
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING, Iterable, List

import numpy as np

from ada.api.transforms import EquationOfPlane
from ada.config import logger
from ada.geom.direction import Direction

from .utils import Counter
from .vector_utils import (
    intersect_calc,
    is_between_endpoints,
    is_parallel,
    vector_length,
)

if TYPE_CHECKING:
    from ada import Assembly, Beam, Part, Pipe, PipeSegStraight, Plate, PrimCyl
    from ada.api.containers import Beams
    from ada.api.member_frames import MemberFrames


def basic_intersect(bm: Beam, margins, all_beam_containers: list[Beams], frames: MemberFrames | None = None):
    """Beams whose volume could touch ``bm``'s -- the candidate set a cross-check then decides on.

    BOX AGAINST BOX, not box against endpoints. ``Beams.get_beams_within_volume`` indexes beams by
    their END NODES, so a beam counted as a candidate only if one of its ends lands inside ``bm``'s
    box. That silently drops the MID-SPAN CROSSING: two long beams crossing away from either's
    ends have no endpoint in the other's box, are never offered to ``beam_cross_check``, and so
    were never a joint however plainly they met. Any filter here only has to ADMIT every pair that
    could touch -- the decision is made downstream and is exact -- so it costs nothing to be
    generous and it costs a real joint to be clever.

    The boxes are in the beams' own frames, or with ``frames`` in the world -- what beams of different
    parts need.
    """
    if bm.section.type == "gensec":
        return bm, []
    try:
        vol = _box_of(bm, frames)
    except ValueError as e:
        logger.error(f"Intersect bbox skipped: {e}\n{traceback.format_exc()}")
        return None

    pad = margins or 0.0
    lo = [float(v) - pad for v in vol[0]]
    hi = [float(v) + pad for v in vol[1]]

    def could_touch(other: Beam) -> bool:
        if other is bm or other == bm:
            return False
        try:
            o_lo, o_hi = _box_of(other, frames)
        except ValueError:
            return True  # a beam whose box cannot be built is offered rather than dropped
        return all(lo[k] <= float(o_hi[k]) + pad and float(o_lo[k]) - pad <= hi[k] for k in range(3))

    beams = filter(could_touch, chain.from_iterable(all_beam_containers))
    return bm, beams


def _box_of(bm: Beam, frames: MemberFrames | None):
    """``bm``'s box in its own frame, or in the world with ``frames``."""
    return bm.bbox().minmax if frames is None else frames.box(bm)


def _beam_box(bm: Beam, frames: MemberFrames | None):
    """:func:`_box_of` as two float lists, or None when the box cannot be built."""
    try:
        o_lo, o_hi = _box_of(bm, frames)
    except ValueError:
        return None
    return [float(v) for v in o_lo], [float(v) for v in o_hi]


def basic_intersect_all(
    beams: Iterable[Beam], margins, all_beam_containers: list[Beams], frames: MemberFrames | None = None
) -> list[tuple[Beam, list]]:
    """``basic_intersect`` for every beam of ``beams`` at once: the same pairs, in the same order, as
    ``[r for r in (basic_intersect(bm, margins, all_beam_containers, frames) for bm in beams) if r]``, with each
    candidate set a list.

    ``basic_intersect`` tests a beam against every beam of the containers, which is quadratic in the size of the
    model: 16 000 beams make 256 million box tests in Python. Here the boxes are binned in a grid
    (:class:`ada.core.spatial_grid.AabbGrid`) once, and each beam is tested -- with the same comparisons -- against
    the beams in the cells its box covers.
    """
    from ada.core.spatial_grid import AabbGrid

    pad = margins or 0.0
    others = list(chain.from_iterable(all_beam_containers))
    n = len(others)
    o_lo = np.full((n, 3), -np.inf)
    o_hi = np.full((n, 3), np.inf)
    for j, other in enumerate(others):
        box = _beam_box(other, frames)
        if box is not None:  # a beam whose box cannot be built is offered rather than dropped
            o_lo[j], o_hi[j] = box
    grid_lo = np.where(np.isfinite(o_lo), o_lo - pad, -np.inf)
    grid_hi = np.where(np.isfinite(o_hi), o_hi + pad, np.inf)
    grid = AabbGrid(grid_lo, grid_hi)

    results = []
    for bm in beams:
        if bm.section.type == "gensec":
            results.append((bm, []))
            continue
        try:
            vol = _box_of(bm, frames)
        except ValueError as e:
            logger.error(f"Intersect bbox skipped: {e}\n{traceback.format_exc()}")
            continue
        lo = np.array([float(v) - pad for v in vol[0]])
        hi = np.array([float(v) + pad for v in vol[1]])
        cand = grid.candidates(lo, hi)
        if len(cand):
            c_lo, c_hi = o_lo[cand], o_hi[cand]
            # The comparisons of `basic_intersect.could_touch`; a beam without a box (inf bounds) passes.
            keep = np.all((lo <= c_hi + pad) & (c_lo - pad <= hi), axis=1)
            cand = cand[keep]
        results.append((bm, [others[j] for j in cand if not (others[j] is bm or others[j] == bm)]))
    return results


def beam_cross_check(bm1: Beam, bm2: Beam, outofplane_tol=0.1):
    """Calculate intersection of beams and return point, s, t.

    The nodes are taken as they are, in each beam's own frame: the two beams must share one. For beams of
    different parts, see ``frames`` of :func:`are_beams_connected`."""
    return _cross_check(bm1, bm2, (bm1.n1.p, bm1.n2.p), (bm2.n1.p, bm2.n2.p), outofplane_tol)


def _cross_check(bm1: Beam, bm2: Beam, ends1, ends2, outofplane_tol):
    p_check = is_parallel
    i_check = intersect_calc
    v_len = vector_length
    a, b = ends1
    c, d = ends2

    ab = b - a
    cd = d - c

    s, t = i_check(a, c, ab, cd)

    ab_ = a + s * ab
    cd_ = c + t * cd

    if p_check(ab, cd):
        logger.debug(f"beams {bm1} {bm2} are parallel")
        return None

    if v_len(ab_ - cd_) > outofplane_tol:
        logger.debug("The two lines do not intersect within given tolerances")
        return None

    return ab_, s, t


def are_beams_connected(
    bm1: Beam, beams: List[Beam], out_of_plane_tol, point_tol, nodes, nmap, frames: MemberFrames | None = None
) -> None:
    """Record in ``nodes`` and ``nmap`` (node to beams) where ``bm1`` meets each of ``beams``.

    With ``frames`` the beams are compared, and the nodes placed, in world coordinates. Without, in the beams' own
    frames, which all of them then have to share."""
    # TODO: Function should be renamed, or return boolean. Unclear what the function does at the moment
    from ada import Node

    def ends_of(bm: Beam):
        return (bm.n1.p, bm.n2.p) if frames is None else frames.ends(bm)

    ends1 = ends_of(bm1)
    for bm2 in beams:
        if bm1 == bm2:
            continue

        ends2 = ends_of(bm2)
        res = _cross_check(bm1, bm2, ends1, ends2, out_of_plane_tol)
        if res is None:
            continue
        point, s, t = res
        t_len = (abs(t) - 1) * bm2.length
        s_len = (abs(s) - 1) * bm1.length
        if t_len > bm2.length / 2 or s_len > bm1.length / 2:
            continue
        if point is not None:
            # The MIDPOINT of the two closest points, not the one on bm1's line. `beam_cross_check`
            # returns the point on the FIRST member, so a near miss inside the out-of-plane
            # tolerance yields a different point depending on which member is asked -- up to the
            # tolerance apart, far beyond `point_tol`, so the two never merge and ONE physical
            # contact is registered as TWO joints. Computed here rather than in `beam_cross_check`,
            # whose `s`/`t` callers (the joint detailers) want the point on a specific member.
            cd_ = ends2[0] + t * (ends2[1] - ends2[0])
            new_node = Node((point + cd_) / 2.0)
            n = nodes.add(new_node, point_tol=point_tol)
            if n not in nmap.keys():
                nmap[n] = [bm1]
            if bm1 not in nmap[n]:
                nmap[n].append(bm1)
            if bm2 not in nmap[n]:
                nmap[n].append(bm2)


def are_plates_touching(pl1: Plate, pl2: Plate, tol=1e-3) -> bool:
    """Check if two plates are within tolerance of each other.

    Delegates to ``plates_min_distance``, which is the same question already
    answered against the active CAD backend -- and cached per plate-GUID pair.
    This function used to duplicate that logic against pythonocc directly, which
    is how it got left behind when the rest of the module moved to the backend:
    it built its own distance from ``solid_occ()``, and ``solid_occ()`` returns
    an active-backend handle (an adacpp ``ShapeHandle`` by default), which the
    pythonocc ``BRepExtrema_DistShapeShape`` loaders reject with
    ``TypeError: ... argument 2 of type 'TopoDS_Shape const &'``. So it raised on
    every call under the default backend. Nothing in the repo calls it, which is
    why nothing noticed.

    Returns a plain bool rather than the old ``BRepExtrema_DistShapeShape``
    object, which exists only on the pythonocc path. Note that it deliberately
    does NOT forward the distance: ``plates_min_distance`` returns ``0.0`` for
    coincident plates, which is falsy, so a caller testing the result for
    truthiness would read the most clearly-touching case as "not touching". A
    bool has no such edge, and a caller reaching for the old ``.Value()`` gets a
    loud ``AttributeError`` rather than a silently wrong number.
    """
    from ada.core.clash_distance import plates_min_distance

    # `is not None`, not truthiness -- see the 0.0 note above.
    return plates_min_distance(pl1, pl2, tol) is not None


def filter_away_beams_along_plate_edges(
    pl: Plate, beams: Iterable[Beam], frames: MemberFrames | None = None
) -> List[Beam]:
    """``beams`` without the ones that lie along an edge of ``pl``. A beam of another frame than the plate's is
    compared with it in the world."""
    from ada.api.member_frames import MemberFrames

    frames = frames or MemberFrames()
    beams = list(beams)
    near = {id(bm) for bm in beams if frames.same_frame(pl, bm)}
    along = _beams_along_edges(
        [bm for bm in beams if id(bm) in near],
        [tuple(n) for n in pl.poly.points3d],
        [seg.direction for seg in pl.poly.segments3d],
        [n.p for n in pl.nodes],
        lambda bm: (bm.n1.p, bm.n2.p, bm.xvec),
        lambda a, b: a == b,
    )
    far = [bm for bm in beams if id(bm) not in near]
    if far:
        tol = _in_units_of(pl, _FRAME_TOL_M)
        along |= _beams_along_edges(
            far,
            [tuple(p) for p in frames.points(pl, pl.poly.points3d)],
            [frames.direction(pl, seg.direction) for seg in pl.poly.segments3d],
            [frames.point(pl, n.p) for n in pl.nodes],
            lambda bm: (*frames.ends(bm), Direction(*frames.xvec(bm))),
            lambda a, b: bool(np.allclose(a, b, rtol=0.0, atol=tol)),
        )
    return [bm for bm in beams if id(bm) not in along]


def _beams_along_edges(beams, corners, edge_vectors, nodes, line_of, same) -> set[int]:
    """The ids of those of ``beams`` along an edge of the plate that has ``corners``, ``edge_vectors`` and
    ``nodes``. ``line_of`` gives a beam's ends and axis, ``same`` tells whether two points are one."""
    # filter away all beams with both ends on any of corner points of the plate
    along = set()

    # todo: check if beam aligned to the plate edge but exceed the plate edge and will not have a point inside edge
    for bm in beams:
        p1, p2, xvec = line_of(bm)
        t1 = tuple(p1)
        t2 = tuple(p2)
        is_aligned_to_one_of_edges = False
        for edge_vec in edge_vectors:
            if edge_vec.is_equal(xvec):
                is_aligned_to_one_of_edges = True
                break
        is_along_edge = False
        if is_aligned_to_one_of_edges:
            for p in nodes:
                if is_between_endpoints(p, p1, p2, incl_endpoints=True):
                    is_along_edge = True
                    break

        if is_along_edge:
            along.add(id(bm))
            continue

        cindex = next((i for i, corner in enumerate(corners) if same(t1, corner)), None)
        if cindex is not None:
            nextp = corners[0] if cindex == len(corners) - 1 else corners[cindex + 1]
            prevp = corners[cindex - 1]

            if same(t2, nextp) or same(t2, prevp):
                along.add(id(bm))

    return along


def filter_beams_along_plate_edges(pl: Plate, beams: Iterable[Beam]):
    from .vector_utils import is_clockwise, is_on_line

    corners = [n for n in pl.poly.points3d]
    corners += [corners[0]]
    if is_clockwise(corners):
        corners.reverse()

    # Evalute Corner Points
    crossing_beams = []
    for s, e in zip(corners[:-1], corners[1:]):
        li = (s, e)
        res = [x for x in map(is_on_line, [(li, bm) for bm in beams]) if x is not None]
        crossing_beams += filter(lambda x: x not in crossing_beams, [r[1] for r in res])

    return crossing_beams


def _beam_reach(bm: Beam) -> float:
    """How far a beam's BODY can sit from its axis -- half its largest section dimension.

    A beam attached to a plate is not required to have its axis in the plate: a girder carrying an
    eccentricity of half its depth has an axis half a section below the plate it holds up, and the
    same girder read back from IFC has that offset baked into the axis instead. Both are the same
    steel touching the same plate, so the test has to be "does this beam's body reach the plate",
    not "is this beam's axis inside it".
    """
    sec = getattr(bm, "section", None)
    if sec is None:
        return 0.0
    dims = [getattr(sec, attr, None) for attr in ("h", "w_top", "w_btn", "r")]
    sizes = [abs(float(d)) for d in dims if d is not None]
    if not sizes:
        return 0.0
    return 0.5 * max(sizes)


class BeamMidspanIndex:
    """The beams' mid-span points and reaches, built once for many :func:`find_beams_connected_to_plate` queries.

    Building it is the costly part of the query (a ``Nodes`` container of every beam's mid-span point), so a caller
    asking for many plates against one set of beams builds it once instead of once per plate.

    The points are in the world, by the whole placement of each beam. ``frames`` can be shared with a caller that
    reads the same members.
    """

    def __init__(self, beams: Iterable[Beam], frames: MemberFrames | None = None):
        from ada import Node
        from ada.api.containers import Nodes
        from ada.api.member_frames import MemberFrames

        self.frames = frames or MemberFrames()
        self.beams = list(beams)
        nid = Counter(1)
        self.mids = {}
        for bm in self.beams:
            self.mids[id(bm)] = np.asarray(self.frames.point(bm, (bm.n2.p + bm.n1.p) / 2), dtype=float)
        self.nodes = Nodes([Node(self.mids[id(bm)], next(nid), refs=[bm]) for bm in self.beams])
        self.reaches = {id(bm): _beam_reach(bm) for bm in self.beams}
        self.widest = max(self.reaches.values(), default=0.0)


def find_beams_connected_to_plate(
    pl: Plate, beams: list[Beam], tol: float | None = None, index: BeamMidspanIndex | None = None
) -> list[Beam]:
    """Beams whose mid-span reaches the plate: inside its bounding box, grown by the beam's own
    half-section (see :func:`_beam_reach`) plus ``tol``, which defaults to the plate's thickness.

    WHY IT IS NOT A PLAIN "is the midpoint inside the box" TEST. A plate's bounding box is a slab a
    few millimetres thick, and the beams this is meant to find are precisely the ones lying ON one
    of its faces -- so an untolerated test decides membership on the last bits of a float, and the
    same structure answers differently depending on how its beam axes happen to be expressed.
    Measured on one demo frame: adapy's own model found 16 beams per plate, the same model read
    back from IFC (where a beam's eccentricity is baked into its axis rather than carried beside
    it) found 0, and a clash check lost two thirds of its plate joints on a round trip.

    ``index`` is a :class:`BeamMidspanIndex` of ``beams``, for a caller asking this for many plates: built once, it
    keeps the query from rebuilding it per plate. The answer is the same with or without it.

    The plate's box is along the axes of its OWN frame, and a mid-span is taken into that frame: a box along the
    world's axes round a turned plate would reach far beyond it.
    """
    if index is None:
        index = BeamMidspanIndex(beams)
    mids = index.mids
    reaches = index.reaches

    if tol is None:
        tol = abs(float(pl.t))

    bbox = pl.bbox()
    pmin = np.asarray(bbox.p1, dtype=float)
    pmax = np.asarray(bbox.p2, dtype=float)
    # One coarse query with the WIDEST pad, then each candidate is re-tested against its own --
    # a container query takes a single box, and padding every beam by the widest section in the
    # model would pull in beams that only a deeper neighbour could have reached.
    coarse = np.array([tol + index.widest] * 3, dtype=float)
    lo, hi = pmin - coarse, pmax + coarse
    matrix = index.frames.matrix(pl)
    if matrix is not None:
        # The box along the world's axes that holds the plate's, a little larger, so that rounding drops no candidate.
        turn, move = matrix[:3, :3], matrix[:3, 3]
        middle = turn @ ((lo + hi) / 2) + move
        half = np.abs(turn) @ ((hi - lo) / 2)
        half += 1e-9 * max(1.0, float(np.abs(middle).max() + half.max()))
        lo, hi = middle - half, middle + half
    res = index.nodes.get_by_volume(lo, hi)

    all_beams_within = []
    for node in res:
        for bm in node.refs:
            pad = tol + reaches.get(id(bm), 0.0)
            mid = mids.get(id(bm))
            if mid is None:
                continue
            if matrix is not None:
                if index.frames.same_frame(pl, bm):
                    mid = np.asarray((bm.n2.p + bm.n1.p) / 2, dtype=float)
                else:
                    mid = np.linalg.solve(turn, mid - move)
            if np.all(mid >= pmin - pad) and np.all(mid <= pmax + pad):
                all_beams_within.append(bm)
    return all_beams_within


def penetration_check(part: Part):
    a = part.get_assembly()
    cog = part.nodes.vol_cog()
    normal = part.placement.zdir
    for p in a.get_all_subparts():
        for pipe in p.pipes:
            for segment in pipe.segments:
                if type(segment) is PipeSegStraight:
                    assert isinstance(segment, PipeSegStraight)
                    p1, p2 = segment.p1, segment.p2
                    v1 = (p1.p - cog) * normal
                    v2 = (p2.p - cog) * normal
                    if np.dot(v1, v2) < 0:
                        part.add_boolean(
                            PrimCyl(f"{p.name}_{pipe.name}_{segment.name}_pen", p1.p, p2.p, pipe.section.r + 0.1)
                        )


@dataclass
class PipeClash:
    seg: PipeSegStraight
    plate: Plate

    @staticmethod
    def pipe_penetration_check(a: Assembly) -> list[PipeClash]:
        plates = list(a.get_all_physical_objects(by_type=Plate))
        pipes = list(a.get_all_physical_objects(by_type=Pipe))
        pipe_segments = []
        for pipe in pipes:
            pipe_segments += list(filter(lambda x: isinstance(x, PipeSegStraight), pipe.segments))

        clashes = []

        for seg in pipe_segments:
            p1 = seg.p1.p
            p2 = seg.p2.p
            for plate in plates:
                origin = plate.placement.origin
                normal = plate.placement.zdir

                v1 = (p1 - origin) * normal
                v2 = (p2 - origin) * normal
                is_clashing = np.dot(v1, v2) < 0
                if is_clashing:
                    logger.debug(f"{seg.name=} {is_clashing=} with {plate.name=}")
                    clashes.append(PipeClash(seg, plate))
        return clashes

    def reinforce_plate_pipe_pen(self, add_to_layer: str = None):
        seg = self.seg
        plate = self.plate

        p1 = seg.p1.p
        p2 = seg.p2.p

        pipe = seg.parent
        part = plate.parent

        # Cut away in plate and stringers here
        name = f"{plate.name}_{pipe.name}_{seg.name}_pen"
        part.add_boolean(PrimCyl(name, p1, p2, seg.section.r + 0.1), add_to_layer=add_to_layer)

        # specify reinforcement here
        reinforce_name = Counter(prefix=f"{plate.name}_{pipe.name}_{seg.name}_reinf_")

        eop = EquationOfPlane(plate.placement.origin, plate.placement.zdir, plate.placement.ydir)
        xdir, ydir, zdir = eop.get_lcsys()

        pp = eop.project_point_onto_plane(p1) + plate.t * plate.placement.zdir

        dist = 3 * seg.section.r

        bm_p1 = pp - dist * xdir - dist * ydir
        bm_p2 = pp + dist * xdir - dist * ydir
        bm_p3 = pp + dist * xdir + dist * ydir
        bm_p4 = pp - dist * xdir + dist * ydir

        part.add_beam(Beam(next(reinforce_name), bm_p1, bm_p2, "HP140x8"), add_to_layer=add_to_layer)
        part.add_beam(Beam(next(reinforce_name), bm_p2, bm_p3, "HP140x8"), add_to_layer=add_to_layer)
        part.add_beam(Beam(next(reinforce_name), bm_p3, bm_p4, "HP140x8"), add_to_layer=add_to_layer)
        part.add_beam(Beam(next(reinforce_name), bm_p4, bm_p1, "HP140x8"), add_to_layer=add_to_layer)


@dataclass
class PlateConnections:
    mid_span_connected: dict[Plate, list[Plate]]
    edge_connected: dict[Plate, list[Plate]]


def _classify_connection(
    source: Plate,
    target: Plate,
    hits: list[np.ndarray],
    clears: list[np.ndarray],
    parallel: bool,
    edge_conn: dict[Plate, list[Plate]],
    mid_conn: dict[Plate, list[Plate]],
) -> None:
    """
    Decide whether `target` is an edge‐ or mid‐span connection of `source`,
    and record it in the appropriate dict. Kept in sync with the inlined
    classifier in `find_edge_connected_perpendicular_plates` (which is what the
    meshing pipeline actually calls); see the rationale there.
    """
    if not parallel and len(clears) == 2:
        mid_conn.setdefault(source, []).append(target)
    elif (
        (parallel and len(clears) == 2)
        or (len(hits) == 2 and len(clears) == 0)
        or (not parallel and len(hits) >= 2 and len(clears) == 1)
    ):
        edge_conn.setdefault(source, []).append(target)


#: The touch tolerance of ``plates_min_distance`` (its default ``tol``), the one the plate pairing below asks with.
_PLATE_TOUCH_TOL = 1e-3

#: Within this [m], points of two members in different frames are one point. A placement's axes are kept to a few
#: decimals, so a point far out in a turned part is some micrometres from where it was meant to be.
_FRAME_TOL_M = 1e-5


def _in_units_of(obj, metres: float) -> float:
    """``metres`` in the length unit of ``obj``."""
    from ada.base.units import Units

    return metres * Units.get_scale_factor(Units.M, obj.units)


class _PlateOutlines:
    """Plates' corners, planes and normals, to compare two plates in one system: the plates' own where they share
    it, so that a placement of both changes no answer, and the world otherwise."""

    def __init__(self, plates: Iterable[Plate], frames: MemberFrames | None = None):
        from ada.api.member_frames import MemberFrames

        self.frames = frames or MemberFrames()
        frame_numbers: dict[bytes | None, int] = {}
        self._frame: dict[int, int] = {}
        self._own: dict[int, tuple] = {}
        self._world: dict[int, tuple] = {}
        for pl in plates:
            matrix = self.frames.matrix(pl)
            # + 0.0: a negative zero is a zero
            key = None if matrix is None else (matrix + 0.0).tobytes()
            self._frame[id(pl)] = frame_numbers.setdefault(key, len(frame_numbers))
            own = (pl.poly.origin, pl.poly.normal, pl.poly.ydir, np.asarray(pl.poly.points3d, dtype=float))
            self._own[id(pl)] = self._outline(*own)
            if matrix is None:
                self._world[id(pl)] = self._own[id(pl)]
        self.one_frame = len(frame_numbers) < 2

    @staticmethod
    def _outline(origin, normal, ydir, points) -> tuple[EquationOfPlane, Direction, np.ndarray]:
        return EquationOfPlane(origin, normal, ydir), normal, points

    def _in_world(self, pl: Plate) -> tuple[EquationOfPlane, Direction, np.ndarray]:
        known = self._world.get(id(pl))
        if known is None:
            frames, poly = self.frames, pl.poly
            known = self._world[id(pl)] = self._outline(
                frames.point(pl, poly.origin),
                frames.direction(pl, poly.normal),
                frames.direction(pl, poly.ydir),
                frames.points(pl, poly.points3d),
            )
        return known

    def share_frame(self, pl1: Plate, pl2: Plate) -> bool:
        return self._frame[id(pl1)] == self._frame[id(pl2)]

    def pair(self, pl1: Plate, pl2: Plate) -> tuple[tuple, tuple]:
        """(plane, normal, corners) of both, in one system."""
        if self.share_frame(pl1, pl2):
            return self._own[id(pl1)], self._own[id(pl2)]
        return self._in_world(pl1), self._in_world(pl2)


def _plate_world_boxes(plates: list[Plate], pad: float) -> tuple[np.ndarray, np.ndarray]:
    """World axis-aligned boxes of the plates' solids, grown by ``pad`` -- boxes that hold what
    ``plates_min_distance`` measures, so two plates whose boxes do not overlap are farther apart than ``pad``.

    The box of each cached local solid (``backend.bbox(optimal=False)``, a loose box that holds the shape), its eight
    corners taken to world. A plate whose box cannot be found gets an infinite one: it is offered to every plate.
    """
    from ada.cad import active_backend
    from ada.cad.shape_cache import get_solid_occ

    backend = active_backend()
    n = len(plates)
    lo = np.full((n, 3), -np.inf)
    hi = np.full((n, 3), np.inf)
    for i, pl in enumerate(plates):
        try:
            box = np.asarray(backend.bbox(get_solid_occ(pl), optimal=False), dtype=float)
        except Exception as e:  # noqa: BLE001 - no box: offer the plate to every other one
            logger.debug(f"no bounding box for {pl.name}: {e}")
            continue
        if box.shape != (6,) or not np.all(np.isfinite(box)):
            continue
        b_lo, b_hi = box[:3], box[3:]
        matrix = pl.world_matrix()
        if matrix is not None:
            corners = np.array(
                [[x, y, z, 1.0] for x in (b_lo[0], b_hi[0]) for y in (b_lo[1], b_hi[1]) for z in (b_lo[2], b_hi[2])]
            )
            world = (np.asarray(matrix, dtype=float) @ corners.T).T[:, :3]
            b_lo, b_hi = world.min(axis=0), world.max(axis=0)
        # A relative margin on top of `pad` keeps rounding in the box or the transform from dropping a touching pair.
        margin = pad + 1e-9 * max(1.0, float(np.max(np.abs(np.concatenate([b_lo, b_hi])))))
        lo[i] = b_lo - margin
        hi[i] = b_hi + margin
    return lo, hi


def find_edge_connected_perpendicular_plates(
    plates: list[Plate], frames: MemberFrames | None = None, *, tolerances_in_metres: bool = False
) -> PlateConnections:
    """Find all plates that are connected at an edge and are perpendicular to that edge.

    Plates of different frames are compared in the world, with tolerances that are the same length in every unit.
    Plates that share a frame are compared in it, with the tolerances in the model's unit -- in millimetres they are
    a thousandth of what they are in metres -- or, with ``tolerances_in_metres``, with the same lengths in every unit.
    """
    # OCC-backend solid build/distance — imported lazily so this module stays
    # importable under a non-OCC CAD backend (e.g. adacpp). See the internal design notes.
    from ada.cad.shape_cache import get_solid_occ
    from ada.core.clash_distance import plates_min_distance

    # 1) Precompute every per‐plate bit once
    pdata: dict[str, Plate] = {}
    for pl in plates:
        pdata[pl.guid] = pl

        # build & cache its solid once
        get_solid_occ(pl)
    outlines = _PlateOutlines(pdata.values(), frames)

    edge_connected: dict[Plate, list[Plate]] = {}
    mid_span_connected: dict[Plate, list[Plate]] = {}

    # Only plates whose bodies come within the touch tolerance of `plates_min_distance` can pass test c) below, so
    # each plate is offered the plates whose world boxes, grown by that tolerance, overlap its own -- found in a grid
    # instead of by trying every other plate (quadratic: 2000 plates are 4 million pairs, each with a numpy test).
    from ada.core.spatial_grid import AabbGrid

    entries = list(pdata.items())
    near_touch_tol, near_tol = _PLATE_TOUCH_TOL, 1e-6
    if tolerances_in_metres and entries:
        near_touch_tol, near_tol = (_in_units_of(entries[0][1], tol) for tol in (near_touch_tol, near_tol))
    touch_tol = near_touch_tol
    if not outlines.one_frame:
        touch_tol = max(touch_tol, _in_units_of(entries[0][1], _PLATE_TOUCH_TOL))
    lo, hi = _plate_world_boxes([pl for _, pl in entries], pad=touch_tol)
    grid = AabbGrid(lo, hi)

    # 2) *Exact* same nested‐loop + classification as your old code, over the candidates in the same order
    for i1, (guid1, pl1) in enumerate(entries):
        cand = grid.candidates(lo[i1], hi[i1])
        cand = cand[np.all((lo[cand] <= hi[i1]) & (lo[i1] <= hi[cand]), axis=1)]
        for i2 in cand:
            guid2, pl2 = entries[i2]
            if guid1 == guid2:
                continue

            (eq1, n1, pts1), (_, n2, pts2) = outlines.pair(pl1, pl2)
            in_one_frame = outlines.share_frame(pl1, pl2)
            tol = near_tol if in_one_frame else _in_units_of(pl1, _FRAME_TOL_M)

            # a) must be perpendicular
            parallel = n1.is_equal(n2)

            # b) find intersection‐points of pl2’s corners in pl1’s plane
            hits = eq1.return_points_in_plane(pts2, tol)
            if hits.size == 0:
                continue

            # c) must actually touch
            if plates_min_distance(pl1, pl2, near_touch_tol if in_one_frame else touch_tol) is None:
                continue

            # d) of those hits, which lie *strictly inside* pl1?
            #    (we compare against its corner‐points, with a tiny tol)
            clears = []
            for pt in hits:
                if not any(np.allclose(pt, corner, atol=tol) for corner in pts1):
                    clears.append(pt)

            # Classify the (touching) contact so it gets imprinted. ``hits`` are pl2
            # corners lying in pl1's plane; ``clears`` are those NOT at a pl1 corner. A
            # shared edge of nonzero length needs >= 2 in-plane corners whose endpoints
            # are at pl1 corners (clears==0), strictly interior (clears==2), or a mix
            # (clears==1, a T-junction). This is a strict superset of the original two
            # tests plus the previously-dropped T-junction case, which fell through
            # both branches and left coincident-but-distinct nodes along the edge. Both
            # buckets imprint via occ.fragment; the split only orders the passes.
            if not parallel and len(clears) == 2:
                mid_span_connected.setdefault(pl1, []).append(pl2)
            elif (
                (parallel and len(clears) == 2)
                or (len(hits) == 2 and len(clears) == 0)
                or (not parallel and len(hits) >= 2 and len(clears) == 1)
            ):
                edge_connected.setdefault(pl1, []).append(pl2)

    return PlateConnections(mid_span_connected, edge_connected)


def find_plates_that_share_only_1_edge(plates) -> dict[Plate, list[Plate]]:
    """Find all plates that are connected to a plate edge and are perpendicular to that edge"""
    plates = list(plates)
    edge_connected = dict()

    outlines = _PlateOutlines(plates)

    for pl1 in plates:
        for pl2 in plates:
            if pl1 == pl2:
                continue
            (eop, _, p13d), (_, _, p23d) = outlines.pair(pl1, pl2)
            if outlines.share_frame(pl1, pl2):
                in_plane_tol, corner_tol = 1e-6, 0.0
            else:
                in_plane_tol = corner_tol = _in_units_of(pl1, _FRAME_TOL_M)
            res = eop.return_points_in_plane(p23d, in_plane_tol)
            # pop out the elements in the numpy array res that are rows in p13d
            res_clear = [r for r in res if not any(np.all(np.abs(r - p) <= corner_tol) for p in p13d)]
            if len(res_clear) == 2:
                if pl1 not in edge_connected:
                    edge_connected[pl1] = []
                edge_connected[pl1].append(pl2)

    return edge_connected
