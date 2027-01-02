from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Any, ClassVar, Iterable, List, Union

import numpy as np
import pyquaternion as pq

import ada
from ada.core.vector_transforms import normal_to_points_in_plane, transform_3x3
from ada.core.vector_utils import (
    calc_xvec,
    calc_yvec,
    is_exact_identity_rot_matrix,
    unit_vector,
)
from ada.geom.direction import Direction
from ada.geom.placement import XV, YV, ZV, Axis2Placement3D, O
from ada.geom.points import Point

if TYPE_CHECKING:
    from ada import Part
    from ada.base.physical_objects import BackendGeom


@dataclass
class Transform:
    translation: np.ndarray = None
    rotation: Rotation = None


@dataclass
class Rotation:
    origin: Iterable[float, float, float]
    vector: Iterable[float, float, float]
    angle: float

    def to_rot_matrix(self):
        my_quaternion = pq.Quaternion(axis=self.vector, degrees=self.angle)
        return my_quaternion.rotation_matrix

    def rotate_point(self, p: Union[tuple, list]):
        p1 = np.array(self.origin)
        rot_mat = self.to_rot_matrix()
        p_norm = np.array(p) - p1
        res = p1 + p_norm @ rot_mat.T
        return res


def import_transform_matrix(scale=None, transform=None, rotate: Rotation | None = None) -> np.ndarray | None:
    """One 4x4 matrix for an import's ``scale`` / ``transform`` / ``rotate``, or None if all unset.

    Applied in that order to each point: scale about the world origin, then rotate by
    ``rotate.angle`` degrees about the axis through ``rotate.origin`` along ``rotate.vector``,
    then translate by ``transform`` (a ``Placement``'s origin, or an (x, y, z)).

    The order is stated because it was never defined before: the OCC-only import set each
    one on the same gp_Trsf, and every gp_Trsf setter REPLACES the transform -- so passing
    more than one kept only the last and dropped the others without a word.
    """
    if scale is None and transform is None and rotate is None:
        return None
    m = np.eye(4)
    if scale is not None:
        m = np.diag([float(scale)] * 3 + [1.0]) @ m
    if rotate is not None:
        r = np.asarray(rotate.to_rot_matrix(), dtype=float)
        o = np.asarray(rotate.origin, dtype=float)
        rot = np.eye(4)
        rot[:3, :3] = r
        rot[:3, 3] = o - r @ o
        m = rot @ m
    if transform is not None:
        if isinstance(transform, Placement):
            t = np.asarray(transform.origin, dtype=float)
        elif isinstance(transform, (tuple, list, np.ndarray)):
            t = np.asarray(transform, dtype=float)
        else:
            raise ValueError(f'Unrecognized transform input type "{type(transform)}"')
        tr = np.eye(4)
        tr[:3, 3] = t
        m = tr @ m
    return m


def _fingerprints_match(a: tuple, b: tuple) -> bool:
    """Identity-compare two ancestry fingerprints.

    ``is`` rather than ``==`` on purpose: the members are ndarrays, whose
    ``==`` is elementwise, and object identity is exactly the guarantee wanted
    here (see :meth:`Placement._ancestry_fingerprint`).
    """
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x is not y:
            return False
    return True


class Placement:
    def __init__(self, origin: Iterable | Point = None, xdir=None, ydir=None, zdir=None, scale=1.0, parent=None):
        from ada.api.computed_placement import ComputedPlacement

        self._origin: Iterable | Point = origin

        # validate origin
        if self.origin is None:
            self.origin = O()
        elif not isinstance(self.origin, Point):
            # Check if origin is a common point
            if hasattr(self.origin, "__iter__") and len(self.origin) == 3:
                if tuple(self.origin) == (0.0, 0.0, 0.0):
                    self.origin = O()
                else:
                    self.origin = Point(*self.origin)
            else:
                self.origin = Point(*self.origin)

        self._xdir: Iterable | Direction = xdir
        self._ydir: Iterable | Direction = ydir
        self._zdir: Iterable | Direction = zdir
        self._scale: float = scale
        self._parent = parent

        self._is_identity: bool = None
        self._computed_placement: ComputedPlacement = None
        self._abs_memo: dict[bool, tuple[tuple, Placement]] | None = None

    def _init_computed_placement(self):
        """Lazy initialization of computed placement."""
        from ada.api.computed_placement import create_computed_placement_from_placement

        self._computed_placement = create_computed_placement_from_placement(self._xdir, self._ydir, self._zdir)

    def __getitem__(self, key):
        return [self.xdir, self.ydir, self.zdir][key]

    @staticmethod
    def from_rot_matrix(rot_matrix: np.ndarray, origin=None) -> Placement:
        """A placement from a rotation matrix whose columns are the world directions of the local axes"""
        m = np.asarray(rot_matrix)
        return Placement(origin=origin, xdir=m[:3, 0], ydir=m[:3, 1], zdir=m[:3, 2])

    @staticmethod
    def from_quaternion(quat: pq.Quaternion, origin=None):
        return Placement.from_rot_matrix(quat.rotation_matrix, origin=origin)

    @staticmethod
    def from_axis_angle(axis: list[float], angle: float, origin: Iterable[float | int] = None) -> Placement:
        """Axis is a list of 3 floats, angle is in degrees."""
        q = pq.Quaternion(axis=axis, angle=np.radians(angle))
        return Placement.from_rot_matrix(q.rotation_matrix, origin=origin)

    @staticmethod
    def from_co_linear_points(points: list[Point] | np.ndarray, xdir=None, flip_n=False) -> Placement:
        """Create a placement from a list of points that are co-linear."""
        if not isinstance(points, np.ndarray):
            points = np.asarray(points)

        if points.shape[0] < 3:
            raise ValueError("At least three points are required to define a placement.")

        origin = points[0]
        n = normal_to_points_in_plane(points)
        if flip_n:
            n = -n
        if xdir is None:
            xdir = Direction(points[1] - points[0]).get_normalized()
        else:
            xdir = Direction(xdir).get_normalized()

        ydir = calc_yvec(xdir, n)
        return Placement(origin=origin, xdir=xdir, ydir=ydir, zdir=n)

    @staticmethod
    def from_dirs_precomputed(origin, xdir: Direction, ydir: Direction, zdir: Direction) -> Placement:
        """Build a Placement whose ``ComputedPlacement`` is injected directly.

        The lazy ``xdir``/``ydir``/``zdir`` getters short-circuit on a populated
        ``_computed_placement`` (see :meth:`xdir`), so accessing the directions
        never calls the global ``get_computed_placement_cached`` LRU. That cache
        thrashes on FEM meshes (a distinct placement per element), so the fast
        shell path computes the orientation once and injects it here.

        The three directions must already be normalized and rounded to match the
        output of ``compute_orientation_vec`` (i.e. what the LRU path would have
        produced), otherwise geometry will not match the general construction.
        """
        from ada.api.computed_placement import ComputedPlacement

        place = Placement(origin=origin, xdir=xdir, ydir=ydir, zdir=zdir)
        place._computed_placement = ComputedPlacement(xdir=xdir, ydir=ydir, zdir=zdir)
        return place

    @staticmethod
    def from_axis3d(axis: Axis2Placement3D) -> Placement:
        return Placement(origin=axis.location, xdir=axis.ref_direction, zdir=axis.axis)

    @staticmethod
    def from_4x4_matrix(matrix: np.ndarray) -> Placement:
        # The COLUMNS of a world matrix are the world directions of the local axes, which is what
        # xdir/ydir/zdir are (see ``rot_matrix``). ``from_4x4_matrix(M).get_matrix4x4() == M``, see
        # test_placement_convention.
        matrix = np.asarray(matrix)
        return Placement.from_rot_matrix(matrix[:3, :3], origin=matrix[:3, 3])

    def _is_local_identity(self) -> bool:
        """``True`` when this placement contributes nothing to an ancestry accumulation.

        That is: a zero origin and an identity rotation. Both are exact no-ops
        in IEEE-754 arithmetic (``0.0 + x == x`` and ``R @ I == R``), which is
        what lets :meth:`get_absolute_placement` skip the walk outright rather
        than merely shorten it.

        The rotation test leans on ``Direction`` being value-interned: a
        placement built from the global axes holds *the* ``XV()``/``YV()``/``ZV()``
        objects, so three pointer comparisons settle it. The far more common
        case -- no direction given at all, i.e. the default ``Placement()``
        every element gets -- is settled without resolving the directions.
        """
        origin = self._origin
        if getattr(origin, "shape", None) != (3,):
            return False
        if origin[0] != 0.0 or origin[1] != 0.0 or origin[2] != 0.0:
            return False
        if self._xdir is None and self._ydir is None and self._zdir is None:
            return True
        return self.xdir is XV() and self.ydir is YV() and self.zdir is ZV()

    def get_absolute_placement(self, include_rotations=False) -> Placement:
        """This placement accumulated through its owner's ancestry.

        Treat the result as read-only. It was already free to be ``self`` (an
        unparented placement is its own absolute placement), and the fast paths
        below widen that: elements sharing a container can be handed the same
        resolved object.
        """
        if self.parent is None:
            return self

        # Every element in a part walks the same ancestry to reach the same
        # answer. An element whose own placement is the local identity adds a
        # zero origin and multiplies by an identity rotation, so the accumulation
        # below collapses -- to the last bit -- onto its container's. Resolve
        # that once for the container instead of once per element.
        container = self.frame_holder()
        if container is not None:
            absolute = container.placement.get_absolute_placement(include_rotations)
            if include_rotations:
                return absolute
            # Without rotations only the origin accumulates: the result
            # carries this placement's own axes, not the container's.
            return Placement(origin=absolute.origin, xdir=self.xdir, ydir=self.ydir, zdir=self.zdir)

        return self._resolve_absolute_placement(include_rotations)

    def frame_holder(self) -> Any | None:
        """The container whose absolute placement is also this placement's, because this one adds nothing to it;
        None where this placement has to be resolved for itself."""
        if self.parent is None or not self._is_local_identity():
            return None
        container = self.parent.parent
        container_placement = getattr(container, "placement", None) if container is not None else None
        # Only if the container's placement walks the container's own ancestry. A placement assigned through
        # the ``placement`` setter is left unparented, and then resolves to itself rather than to an
        # accumulation -- walk in that case.
        if container_placement is not None and container_placement.parent is container:
            return container
        return None

    def _ancestry_fingerprint(self, ancestry: list) -> tuple | None:
        """Every object :meth:`_resolve_absolute_placement` reads, for cache validation.

        A placement's rotation is fixed at construction -- ``rot_matrix`` is
        already a ``cached_property``, so the codebase relies on this -- which
        means a placement's *object identity* pins its rotation. ``origin`` is
        the one piece with a setter, so it is recorded separately.

        Returns ``None`` -- meaning "do not cache" -- if any origin on the chain
        is not a :class:`~ada.geom.points.Point`. Point is immutable and
        interned, so recording the object is enough to notice any change; a
        plain ndarray origin could be written through in place behind us, and
        no fingerprint could catch that.
        """
        origin = self._origin
        if type(origin) is not Point:
            return None
        fingerprint = [origin]
        for ancestor in ancestry:
            ancestor_placement = ancestor.placement
            ancestor_origin = ancestor_placement._origin
            if type(ancestor_origin) is not Point:
                return None
            fingerprint.append(ancestor_placement)
            fingerprint.append(ancestor_origin)
        return tuple(fingerprint)

    def _resolve_absolute_placement(self, include_rotations: bool) -> Placement:
        ancestry = self.parent.get_ancestors(include_self=False)
        fingerprint = self._ancestry_fingerprint(ancestry)

        memo = self._abs_memo
        if memo is not None and fingerprint is not None:
            cached = memo.get(include_rotations)
            if cached is not None and _fingerprints_match(cached[0], fingerprint):
                return cached[1]

        # A rigid composition, nearest ancestor first: each ancestor rotates what is below it into its own
        # parent's system and then moves it by its origin. The origin is where the local origin really is in the
        # world, also when the rotations are not asked for.
        current_location = np.asarray(self.origin, dtype=float).copy()
        accumulated_rot_matrix = self.rot_matrix.copy()
        for ancestor in ancestry:
            ancestor_placement = ancestor.placement
            ancestor_rot = ancestor_placement.rot_matrix
            # Skipping no-op rotations (of an identity, or of a zero origin) keeps the result bit-identical to the
            # fast path above, which starts from the container's origin: rotating zeros can turn 0.0 into -0.0.
            if not is_exact_identity_rot_matrix(ancestor_rot):
                if current_location.any():
                    current_location = ancestor_rot @ current_location
                accumulated_rot_matrix = ancestor_rot @ accumulated_rot_matrix
            if current_location.any():
                current_location = current_location + ancestor_placement.origin
            else:
                current_location = np.asarray(ancestor_placement.origin, dtype=float).copy()

        if include_rotations:
            result = Placement.from_rot_matrix(accumulated_rot_matrix, origin=current_location)
        else:
            result = Placement(origin=current_location, xdir=self.xdir, ydir=self.ydir, zdir=self.zdir)

        if fingerprint is not None:
            if memo is None:
                memo = self._abs_memo = {}
            memo[include_rotations] = (fingerprint, result)

        return result

    def rotate(self, axis: Iterable[float], angle: float) -> Placement:
        """Rotate the placement around an axis. Returns a new placement."""
        q0 = pq.Quaternion(matrix=self.rot_matrix)
        q = q0 * pq.Quaternion(axis=axis, angle=np.radians(angle))

        return Placement.from_rot_matrix(q.rotation_matrix, origin=self.origin)

    @property
    def origin(self) -> Point:
        """Get origin using optimized caching."""
        return self._origin

    @origin.setter
    def origin(self, value):
        self._origin = value

    @property
    def xdir(self) -> Direction:
        """Get xdir using optimized caching."""
        if self._computed_placement is None:
            self._init_computed_placement()
        return self._computed_placement.xdir

    @property
    def ydir(self) -> Direction:
        """Get ydir using optimized caching."""
        if self._computed_placement is None:
            self._init_computed_placement()
        return self._computed_placement.ydir

    @property
    def zdir(self) -> Direction:
        """Get zdir using optimized caching."""
        if self._computed_placement is None:
            self._init_computed_placement()
        return self._computed_placement.zdir

    @property
    def scale(self):
        return self._scale

    @property
    def parent(self):
        return self._parent

    @parent.setter
    def parent(self, value):
        self._parent = value

    @cached_property
    def rot_matrix(self):
        """The rotation from the local to the parent system: its COLUMNS are xdir, ydir and zdir.

        ``xdir``/``ydir``/``zdir`` are where the local x, y and z axes point in the parent system, as in an
        ``IfcAxis2Placement3D`` (RefDirection and Axis). So ``rot_matrix @ p + origin`` takes a local point ``p``
        to the parent system.
        """
        return np.column_stack([self.xdir, self.ydir, self.zdir]).astype(float)

    @cached_property
    def is_mirrored(self) -> bool:
        """Whether the axes are left-handed. For a placement in the world, ask its ``get_absolute_placement``."""
        return bool(np.linalg.det(self.rot_matrix) < 0.0)

    @cached_property
    def rot_matrix_inv(self):
        """Inverse of :attr:`rot_matrix`, resolved once per placement.

        One placement is the reference frame for every element transformed
        against it, so the inverse of a single small constant matrix was being
        recomputed once per element. Cached on the same grounds as
        ``rot_matrix`` itself: a placement's rotation is fixed once built.
        """
        return np.linalg.inv(self.rot_matrix)

    def get_matrix4x4(self):
        t = np.array([[self.origin[0]], [self.origin[1]], [self.origin[2]]])
        Rt = np.hstack([self.rot_matrix, t])
        return np.vstack([Rt, np.array([0.0, 0.0, 0.0, 1.0])])

    def transfom_point_to_absolute(self, p: Point) -> Point:
        """
        Transforms a point p from the local system into absolute/global,
        using self.placement. If identity, returns p unchanged.
        """
        from ada import Placement

        ident_place = Placement()
        place_abs = self.get_absolute_placement(include_rotations=True)
        # include translation
        return place_abs.transform_array_from_other_place(np.asarray([p]), ident_place, ignore_translation=False)[0]

    def transform_vector(self, vec: Iterable[float | int], inverse=False) -> np.ndarray:
        """Transform a vector using optimized caching."""
        if not isinstance(vec, np.ndarray):
            vec = np.array(vec)

        vec3d = transform_3x3(self.rot_matrix, np.array([vec]), inverse=inverse)
        return vec3d[0]

    def transform_array_from_other_place(
        self, arr: np.ndarray, other_place: Placement, ignore_translation=False
    ) -> np.ndarray:
        other_rot_matrix = other_place.rot_matrix
        if is_exact_identity_rot_matrix(other_rot_matrix):
            # inv(I) is I and ``M @ I`` is bit-exact M, so both are pure cost.
            # Transforming out of the global frame is the overwhelmingly common
            # case, and it took the inverse of the identity every single time.
            rotation_mat = self.rot_matrix
        else:
            rotation_mat = self.rot_matrix @ other_place.rot_matrix_inv

        if ignore_translation:
            transformed_vec = arr @ rotation_mat.T
        else:
            transformed_vec = (arr - other_place.origin) @ rotation_mat.T + self.origin
        return transformed_vec

    def transform_local_points_to_global(
        self, points2d: Iterable[Iterable[float | int, float | int]], inverse=False
    ) -> np.ndarray:
        if not isinstance(points2d, np.ndarray):
            points2d = np.array(points2d)

        points3d = transform_3x3(self.rot_matrix, np.asarray(points2d))
        points3d += self.origin

        return points3d

    def transform_local_points_back_to_global(self, points2d):
        """Local (2d or 3d) points to the parent system. The same as :meth:`transform_local_points_to_global`."""
        return self.transform_local_points_to_global(points2d)

    def transform_global_points_back_to_local(self, points3d):
        """Transform points from the global coordinate system to the coordinate system of this placement."""
        points3d_ = np.array(points3d) - self.origin
        points2d = transform_3x3(self.rot_matrix, points3d_, inverse=True)
        return points2d[:, :2]

    def transform_global_points_to_local(self, points3d):
        """Transform points from the global coordinate system to the coordinate system of this placement."""
        return self.transform_global_points_back_to_local(points3d)

    def to_axis2placement3d(self, use_absolute_placement=True) -> Axis2Placement3D:
        if use_absolute_placement:
            abs_place = self.get_absolute_placement(include_rotations=True)
            return Axis2Placement3D(location=abs_place.origin, axis=abs_place.zdir, ref_direction=abs_place.xdir)

        return Axis2Placement3D(
            location=self.origin,
            axis=self.zdir.get_normalized(),
            ref_direction=self.xdir.get_normalized(),
        )

    def _is_identity_on_floats(self) -> bool | None:
        """``self == Placement(O(), XV(), YV(), ZV())``, decided on plain floats.

        ``__eq__`` asks, of each of the four vectors, whether the *length* of
        its difference from the identity's is ``> 0.0``. Length is
        ``sqrt(dot(v, v))`` and ``sqrt`` is monotone, so that is the same
        question as whether the sum of the squared components is ``> 0.0`` --
        for every input, not just the well-behaved ones: a NaN component makes
        both the sum and the root NaN (``> 0.0`` false, i.e. "equal"), and
        components so small that their squares underflow to zero sum to zero in
        both (likewise "equal"). Summation order cannot change the answer since
        squares are never negative, so nothing can cancel.

        Asking it this way skips what made the old formulation cost ~35 us a
        call: a whole identity ``Placement``, plus the four ``Point``/
        ``Direction`` differences ``__eq__`` allocates -- each one a trip
        through the value-interning cache -- only to take a norm and discard
        them again.

        Returns ``None`` when this shortcut does not apply and the caller must
        fall back to ``__eq__``: with rounding switched on the difference is
        rounded before its length is taken (which can turn a non-zero
        difference into a zero one), and a vector that is not a plain
        3-component ``Point``/``Direction`` is not what this reasons about.
        """
        if Point.precision is not None or Direction.precision is not None:
            return None

        origin = self._origin
        if type(origin) is not Point or origin.shape != (3,):
            return None

        ox, oy, oz = origin.tolist()
        if ox * ox + oy * oy + oz * oz > 0.0:
            return False

        # The default ``Placement()`` -- the one every element gets -- leaves
        # all three directions unset, and ``compute_orientation_vec`` turns
        # that into exactly the global axes. Settle it without resolving them.
        if self._xdir is None and self._ydir is None and self._zdir is None:
            return True

        xdir, ydir, zdir = self.xdir, self.ydir, self.zdir
        # ``Direction`` is value-interned, so a placement built from the global
        # axes holds *the* ``XV()``/``YV()``/``ZV()`` objects.
        if xdir is XV() and ydir is YV() and zdir is ZV():
            return True

        for vec, unit in ((xdir, (1.0, 0.0, 0.0)), (ydir, (0.0, 1.0, 0.0)), (zdir, (0.0, 0.0, 1.0))):
            if type(vec) is not Direction or vec.shape != (3,):
                return None
            vx, vy, vz = vec.tolist()
            ux, uy, uz = unit
            dx, dy, dz = ux - vx, uy - vy, uz - vz
            if dx * dx + dy * dy + dz * dz > 0.0:
                return False

        return True

    def is_identity(self, use_absolute_placement=True) -> bool:
        place = self.get_absolute_placement() if use_absolute_placement else self
        identical = place._is_identity_on_floats()
        if identical is not None:
            return identical
        return place == _identity_placement()

    def with_zdir(self, new_zdir: Direction | Iterable[float]) -> Placement:
        """Returns a new Placement with the zdir transformed to match new_zdir."""
        if not isinstance(new_zdir, Direction):
            new_zdir = Direction(new_zdir)
        new_zdir = new_zdir.get_normalized()  # Ensure it's a unit vector
        current_zdir = self.zdir

        # If already aligned, return the same placement
        if np.allclose(current_zdir, new_zdir):
            return self

        # Compute rotation quaternion from current zdir to new zdir
        axis = np.cross(current_zdir, new_zdir)
        angle = np.arccos(np.clip(np.dot(current_zdir, new_zdir), -1.0, 1.0))

        if np.allclose(axis, 0):  # If vectors are opposite, choose an arbitrary perpendicular axis
            axis = np.array([1, 0, 0]) if abs(current_zdir[0]) < 0.9 else np.array([0, 1, 0])

        rotation_quat = pq.Quaternion(axis=axis, radians=angle)

        # Apply rotation to the coordinate system vectors
        new_xdir = rotation_quat.rotate(self.xdir)
        new_ydir = rotation_quat.rotate(self.ydir)

        return Placement(origin=self.origin, xdir=new_xdir, ydir=new_ydir, zdir=new_zdir)

    def __eq__(self, other: Placement):
        from ada.core.vector_utils import vector_length

        for prop in ["origin", "xdir", "ydir", "zdir"]:
            if vector_length(getattr(other, prop) - getattr(self, prop)) > 0.0:
                return False

        return True

    def __ne__(self, other: Placement):
        return not self.__eq__(other)

    def with_scaled_origin(self, factor: float) -> Placement:
        """This placement with its origin (a length) multiplied by ``factor``, for a change of
        length unit. The axes, ``scale`` and ``parent`` carry over. A new object rather than an
        in-place edit, so a placement shared by several owners is not scaled once per owner;
        a zero origin (or ``factor == 1``) returns ``self``."""
        origin = [float(c) for c in self.origin]
        if factor == 1.0 or not any(origin):
            return self
        # Copied rather than constructed: the axes need not be computed for this, or computed again
        scaled = copy.copy(self)
        scaled.origin = Point(*(c * factor for c in origin))
        scaled._is_identity = scaled._abs_memo = None
        return scaled

    def copy_to(self) -> Placement:
        """Make a copy of this placement"""

        return Placement(
            origin=self.origin.copy(),
            xdir=self.xdir.copy(),
            ydir=self.ydir.copy(),
            zdir=self.zdir.copy(),
            scale=self.scale,
        )

    def __repr__(self):
        return (
            f"Placement(origin={self.origin}, xdir={self.xdir}, ydir={self.ydir}, zdir={self.zdir}, scale={self.scale})"
        )


@lru_cache(maxsize=1)
def _identity_placement() -> Placement:
    """The identity placement, built once.

    Only ``Placement.is_identity`` uses it, and only as the right-hand side of
    an ``==`` that reads attributes -- it never escapes this module, so the one
    instance can be shared. It is reached only on the paths
    :meth:`Placement._is_identity_on_floats` declines to answer.
    """
    return Placement(O(), XV(), YV(), ZV())


def to_global_points(obj: BackendGeom | Part, points: Iterable) -> np.ndarray:
    """Transform points given in the local system of ``obj`` (e.g. ``Beam.n1.p``) to the global system.

    Uses the same convention as the solid geometry of beams and plates, so that points line up with meshes and
    bodies generated from them.
    """
    points = np.asarray(points, dtype=float)
    place_abs = obj.placement.get_absolute_placement(include_rotations=True)
    if place_abs.is_identity(use_absolute_placement=False):
        return points
    return place_abs.transform_array_from_other_place(np.atleast_2d(points), _identity_placement()).reshape(
        points.shape
    )


def to_local_points(obj: BackendGeom | Part, points: Iterable) -> np.ndarray:
    """The inverse of :func:`to_global_points`: global points expressed in the local system of ``obj``."""
    points = np.asarray(points, dtype=float)
    place_abs = obj.placement.get_absolute_placement(include_rotations=True)
    if place_abs.is_identity(use_absolute_placement=False):
        return points
    return (
        _identity_placement().transform_array_from_other_place(np.atleast_2d(points), place_abs).reshape(points.shape)
    )


def to_global_vectors(obj: BackendGeom | Part, vectors: Iterable) -> np.ndarray:
    """Rotate direction vectors given in the local system of ``obj`` (e.g. ``Beam.xvec``) to the global system."""
    vectors = np.asarray(vectors, dtype=float)
    place_abs = obj.placement.get_absolute_placement(include_rotations=True)
    if is_exact_identity_rot_matrix(place_abs.rot_matrix):
        return vectors
    return place_abs.transform_array_from_other_place(
        np.atleast_2d(vectors), _identity_placement(), ignore_translation=True
    ).reshape(vectors.shape)


@dataclass
class Instance:
    instance_ref: Union["Part", "BackendGeom"]
    placements: List[Placement] = field(default_factory=list)

    def to_list_of_custom_json_matrices(self):
        from pyquaternion import Quaternion

        from ada.core.guid import create_guid

        matrices = [[self.instance_ref.guid, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]]
        for place in self.placements:
            q1 = Quaternion(matrix=np.array(place.rot_matrix))
            rmat = q1.rotation_matrix
            matrices.append(
                [create_guid(), *place.origin.astype(float).tolist(), *np.concatenate(rmat).astype(float).tolist()]
            )

        return matrices


class Plane(Enum):
    XY = "xy"
    XZ = "xz"
    YZ = "yz"


def _as_array(value) -> np.ndarray:
    """``value`` as a float array, unless it is an array already (a Direction or Point stays one)."""
    return value if isinstance(value, np.ndarray) else np.asarray(value, dtype=float)


@dataclass
class EquationOfPlane:
    point_in_plane: tuple | list | np.ndarray
    normal: tuple | list | np.ndarray
    yvec: tuple | list | np.ndarray = None

    PLANE: ClassVar[Plane]

    def __post_init__(self):
        # Accept tuples/lists: the maths below needs arrays (abs(), dot, cross). An array is kept as
        # it is, so a Direction / Point passed in reads back as one.
        self.point_in_plane = _as_array(self.point_in_plane)
        self.normal = _as_array(self.normal)
        if self.yvec is not None:
            self.yvec = _as_array(self.yvec)
        point_in_plane = self.point_in_plane
        normal = self.normal
        x1, y1, z1 = point_in_plane
        a = normal[0]
        b = normal[1]
        c = normal[2]
        self.d = -(a * x1 + b * y1 + c * z1)

    @staticmethod
    def from_arbitrary_points(points):
        points = np.array(points)
        normal = normal_to_points_in_plane(points)
        pip = points[0]
        return EquationOfPlane(pip, normal)

    def calc_distance_to_point(self, point: Iterable | Point) -> float:
        if not isinstance(point, Point):
            point = Point(*point)

        return abs(point.dot(self.normal) + self.d) / np.linalg.norm(self.normal)

    def return_points_in_plane(self, points: np.ndarray, tol: float = 1e-6) -> np.ndarray:
        # Tolerant membership test: a corner that geometrically lies in the plane
        # rarely satisfies ``dot+d == 0`` to bit-exactness once it has been through a
        # placement transform, so an exact comparison silently drops valid points.
        # Compare the signed distance (normalized as in ``calc_distance_to_point``).
        norm = np.linalg.norm(self.normal)
        dist = np.abs(points.dot(self.normal) + self.d) / norm
        return points[dist <= tol]

    def is_point_in_plane(self, point: Iterable, tol: float = 1e-6) -> bool:
        if isinstance(point, np.ndarray) is False:
            point = np.array(point)

        return bool(abs(point.dot(self.normal) + self.d) / np.linalg.norm(self.normal) <= tol)

    def get_lcsys(self):
        if self.yvec is None:
            zvec = unit_vector(self.normal)
            # Use global Z as helper vector unless the normal is (anti-)parallel to it.
            if np.linalg.norm(np.cross(zvec, [0, 0, 1])) < 1e-5:
                vec1 = np.array([1, 0, 0])
            else:
                vec1 = np.array([0, 0, 1])

            self.yvec = unit_vector(calc_yvec(vec1, zvec))

        xvec = unit_vector(calc_xvec(self.yvec, self.normal))

        return [xvec, self.yvec, unit_vector(self.normal)]

    def get_points_in_lcsys_plane(self, p_dist: float = 1, plane: Plane = Plane.XY):
        csys = self.get_lcsys()
        p0 = self.point_in_plane
        vec_map = {
            Plane.XY: (0, 1),
            Plane.XZ: (0, 2),
            Plane.YZ: (1, 2),
        }
        i, j = vec_map.get(plane)
        vec2 = csys[i]
        vec3 = csys[j]

        p1 = p0 + vec2 * p_dist + vec3 * p_dist
        p2 = p0 - vec2 * p_dist + vec3 * p_dist
        p3 = p0 - vec2 * p_dist - vec3 * p_dist
        p4 = p0 + vec2 * p_dist - vec3 * p_dist
        return [p1, p2, p3, p4]

    def project_point_onto_plane(self, point: Iterable) -> ada.Point:
        p = np.array(point)
        # Signed distance in units of |n| (the normal need not be a unit vector).
        dist = (p.dot(self.normal) + self.d) / self.normal.dot(self.normal)
        return ada.Point(p - dist * self.normal)

    def project_point_along_direction(self, point: Iterable, direction: Direction) -> ada.Point:
        """
        Project a point onto the plane along a given direction vector.

        Args:
            point: The point to project
            direction: The direction vector along which to project (Direction object)

        Returns:
            The projected point on the plane

        Raises:
            ValueError: If the direction is parallel to the plane (no intersection)
        """
        p = np.array(point)
        dir_vec = np.array(direction)

        # Check if direction is parallel to the plane
        dot_product = np.dot(dir_vec, self.normal)
        if abs(dot_product) < 1e-10:  # essentially zero
            raise ValueError("Direction vector is parallel to the plane - no intersection possible")

        # Calculate parameter t for the line equation: p + t * dir_vec
        # where the line intersects the plane: (p + t * dir_vec) · normal + d = 0
        t = -(np.dot(p, self.normal) + self.d) / dot_product

        # Calculate intersection point
        intersection = p + t * dir_vec

        return ada.Point(intersection)
