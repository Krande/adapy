"""Where members are in the world: the one way to read them when members of DIFFERENT parts are compared.

A beam's nodes and axis are in its own frame, and a part's placement moves and turns everything below it, so
``n1.p`` of two beams in two parts are numbers of two systems. Their meshes are in world coordinates. Whatever
compares members with each other, or with something measured on meshes, reads them through :class:`MemberFrames`.

Many members share a parent, and resolving a placement walks the whole ancestry, so an instance keeps what it
resolved: one placement per parent. It does not notice a model that changes: make one for each pass over a model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable

import numpy as np

from ada.geom.direction import Direction
from ada.geom.points import Point

if TYPE_CHECKING:
    from ada import Beam

__all__ = ["MemberFrames"]


class MemberFrames:
    """Members' ends, axes and types in world coordinates.

    A member without a placement, its own or an ancestor's, is answered with its own values, not with a
    computed copy of them: nothing changes for it, not even the last bit.
    """

    def __init__(self) -> None:
        # By id, each with the object it is of: kept, so that its id stays its own.
        self._matrices: dict[int, tuple[Any, np.ndarray | None]] = {}
        self._member_types: dict[int, tuple[Any, str]] = {}

    def matrix(self, obj: Any) -> np.ndarray | None:
        """The 4x4 transform from ``obj``'s frame to the world (``BackendGeom.world_matrix``, which the meshes
        are placed by), or None where there is none to apply."""
        known = self._matrices.get(id(obj))
        if known is not None:
            return known[1]
        placement = getattr(obj, "placement", None)
        holder = None if placement is None else placement.frame_holder()
        shared = None if holder is None else self._matrices.get(id(holder))
        if shared is not None:
            matrix = shared[1]
        else:
            matrix = None if placement is None else obj.world_matrix()
            if holder is not None:
                self._matrices[id(holder)] = (holder, matrix)
        self._matrices[id(obj)] = (obj, matrix)
        return matrix

    def point(self, obj: Any, point: Iterable[float]) -> Point | Iterable[float]:
        """``point``, given in ``obj``'s frame, in the world."""
        matrix = self.matrix(obj)
        if matrix is None:
            return point
        return Point(*(matrix[:3, :3] @ np.asarray(point, dtype=float)[:3] + matrix[:3, 3]))

    def points(self, obj: Any, points: Iterable[Iterable[float]]) -> np.ndarray:
        """``points``, an (n, 3) array in ``obj``'s frame, in the world."""
        points = np.asarray(points, dtype=float)
        matrix = self.matrix(obj)
        return points if matrix is None else points @ matrix[:3, :3].T + matrix[:3, 3]

    def direction(self, obj: Any, direction: Direction) -> Direction:
        """``direction``, given in ``obj``'s frame, in the world. Turned (and mirrored) as the body is: a plate's
        normal still points the way the plate is thickened, which the cross product of its turned edges would not."""
        matrix = self.matrix(obj)
        return direction if matrix is None else Direction(*(matrix[:3, :3] @ np.asarray(direction, dtype=float)))

    def same_frame(self, obj1: Any, obj2: Any) -> bool:
        """Whether both are in one frame, so that their own coordinates can be compared as they are."""
        m1, m2 = self.matrix(obj1), self.matrix(obj2)
        return m1 is m2 or (m1 is not None and m2 is not None and np.array_equal(m1, m2))

    def ends(self, beam: Beam) -> tuple[Point, Point]:
        """Where ``beam`` starts and ends."""
        return self.point(beam, beam.n1.p), self.point(beam, beam.n2.p)

    def box(self, obj: Any) -> tuple[Iterable[float], Iterable[float]]:
        """An axis-aligned box that holds ``obj.bbox()``: for a turned object it is looser than the tightest one.
        Raises what ``bbox`` raises."""
        lo, hi = obj.bbox().minmax
        matrix = self.matrix(obj)
        if matrix is None:
            return lo, hi
        corners = np.array([(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        world = corners @ matrix[:3, :3].T + matrix[:3, 3]
        return tuple(world.min(axis=0)), tuple(world.max(axis=0))

    def xvec(self, member: Any) -> Any:
        """``member``'s axis, or None for something that has no single axis (a plate)."""
        from ada.core.utils import round_array

        xvec = getattr(member, "xvec", None)
        matrix = None if xvec is None else self.matrix(member)
        if matrix is None:
            return xvec
        # Rounded as a placement's own axes are: a girder in a part turned about the vertical stays level,
        # rather than a rounding error off it.
        return round_array(matrix[:3, :3] @ np.asarray(xvec, dtype=float))

    def member_type(self, beam: Beam) -> str:
        """``Column`` | ``Girder`` | ``Brace``, by how ``beam`` stands in the world (``Beam.member_type`` goes
        by its own frame)."""
        from ada.api.beams.helpers import member_type_of_axis

        known = self._member_types.get(id(beam))
        if known is None:
            unplaced = self.matrix(beam) is None
            member_type = beam.member_type if unplaced else member_type_of_axis(self.xvec(beam))
            known = self._member_types[id(beam)] = (beam, member_type)
        return known[1]
