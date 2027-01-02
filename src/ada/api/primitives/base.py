from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Iterable, Literal

from ada.api.bounding_box import BoundingBox
from ada.api.transforms import Placement
from ada.base.ifc_types import ShapeTypes
from ada.base.physical_objects import BackendGeom
from ada.base.units import Units
from ada.geom import Geometry
from ada.geom.points import Point
from ada.materials.concept import Material
from ada.materials.utils import get_material

if TYPE_CHECKING:
    import trimesh

    from ada.cad import ShapeHandle
    from ada.cadit.ifc.store import IfcStore


def _bake_placement_into_geometry(geom_wrapper: Geometry, placement: Placement) -> Geometry | None:
    """Return a COPY of ``geom_wrapper`` with ``placement`` folded into the underlying solid's
    ``position``, so a placement-agnostic tessellator renders the shape in world coordinates.

    Only analytic solids (those carrying an ``Axis2Placement3D`` / ``Axis1Placement``
    ``position`` — Box, Sphere, Cylinder, Cone, Extruded/Revolved/Swept area solids) are
    supported; anything else (face sets, B-reps) returns ``None`` so the caller keeps the
    unplaced geometry (a follow-up). Uses the public ``transform_local_points_to_global`` /
    ``transform_vector`` helpers, which encode the (now self-consistent) Placement rotation
    convention — ``transform_local_points_to_global(p) == rot_matrix @ p + origin`` — so the
    location, axis and ref_direction land on the same world frame the tessellator expects.
    """
    import copy

    import numpy as np

    from ada import Direction
    from ada.geom.placement import Axis1Placement, Axis2Placement3D

    abs_p = placement.get_absolute_placement(include_rotations=True)

    def _pt(p):
        q = abs_p.transform_local_points_to_global(np.asarray([[float(p[0]), float(p[1]), float(p[2])]]))[0]
        return Point(q[0], q[1], q[2])

    def _vec(v):
        return abs_p.transform_vector(np.asarray([float(v[0]), float(v[1]), float(v[2])]))

    solid = geom_wrapper.geometry
    pos = getattr(solid, "position", None)
    if isinstance(pos, (Axis2Placement3D, Axis1Placement)):
        new_solid = copy.copy(solid)  # shallow: only ``position`` is replaced
        loc = _pt(pos.location)
        axis = _vec(pos.axis)
        if isinstance(pos, Axis2Placement3D):
            ref = _vec(pos.ref_direction)
            new_solid.position = Axis2Placement3D(loc, Direction(*axis), Direction(*ref))
        else:
            new_solid.position = Axis1Placement(loc, Direction(*axis))
        return Geometry(geom_wrapper.id, new_solid, geom_wrapper.color, bool_operations=geom_wrapper.bool_operations)

    # Point-based / face-set geometries (no ``position``): transform their vertices. Covers
    # tessellated & polygonal face sets and the face-set / surface-model hierarchy
    # (FaceBasedSurfaceModel -> ConnectedFaceSet -> Face -> FaceBound -> PolyLoop). Anything with a
    # non-poly-loop bound (EdgeLoop) or a carried surface returns None (unplaced — a follow-up).
    placed = _bake_placement_into_facelike(solid, _pt)
    if placed is not None:
        return Geometry(geom_wrapper.id, placed, geom_wrapper.color, bool_operations=geom_wrapper.bool_operations)
    return None


def _bake_placement_into_facelike(geom, pt):
    """Return a COPY of a point-based/face-set geometry with every vertex mapped through ``pt``, or
    None if the geometry carries structure we can't transform by moving vertices alone."""
    import ada.geom.curves as geo_cu
    import ada.geom.surfaces as geo_su

    def loop(lp):
        return geo_cu.PolyLoop([pt(p) for p in lp.polygon]) if isinstance(lp, geo_cu.PolyLoop) else None

    def face(f):
        if type(f) is not geo_su.Face:  # a FaceSurface carries a surface we'd also have to move
            return None
        bounds = []
        for b in f.bounds:
            lp = loop(b.bound)
            if lp is None:
                return None
            bounds.append(geo_su.FaceBound(lp, b.orientation))
        return geo_su.Face(bounds=bounds)

    def faces(fs):
        out = []
        for f in fs:
            nf = face(f)
            if nf is None:
                return None
            out.append(nf)
        return out

    if isinstance(geom, (geo_su.TriangulatedFaceSet, geo_su.PolygonalFaceSet)):
        return replace(geom, coordinates=[pt(p) for p in geom.coordinates])
    if isinstance(geom, geo_su.FaceBasedSurfaceModel):
        cfs = []
        for c in geom.fbsm_faces:
            nf = faces(c.cfs_faces)
            if nf is None:
                return None
            cfs.append(geo_su.ConnectedFaceSet(nf))
        return geo_su.FaceBasedSurfaceModel(cfs)
    if isinstance(geom, geo_su.ConnectedFaceSet):
        nf = faces(geom.cfs_faces)
        return geo_su.ConnectedFaceSet(nf) if nf is not None else None
    if isinstance(geom, (geo_su.ClosedShell, geo_su.OpenShell)):
        nf = faces(geom.cfs_faces)
        return type(geom)(nf) if nf is not None else None
    return None


class Shape(BackendGeom):
    IFC_CLASSES = ShapeTypes

    def __init__(
        self,
        name,
        geom: Geometry | list[Geometry] | None = None,
        color=None,
        opacity=1.0,
        mass: float = None,
        cog: Iterable = None,
        material: Material | Literal["S355", "S420"] = None,
        units=Units.M,
        metadata=None,
        guid=None,
        placement=None,
        ifc_store: IfcStore = None,
        ifc_class: ShapeTypes = ShapeTypes.IfcBuildingElementProxy,
        parent=None,
    ):
        if placement is None:
            placement = Placement()
        super().__init__(
            name,
            guid=guid,
            metadata=metadata,
            units=units,
            placement=placement,
            ifc_store=ifc_store,
            color=color,
            opacity=opacity,
            parent=parent,
        )
        # STEP/SAT read paths historically passed the raw OCC
        # ``TopoDS_Shape`` into ``geom`` directly, since the parametric
        # path had nothing to round-trip through. Storing OCC objects
        # as a persistent attribute breaks every "ship this Part across
        # a process boundary" use case (pickle, multiprocessing fork,
        # cache to disk, send over the wire). Detect the OCC type here
        # and route it to the dedicated transient slot ``_occ_cache``
        # instead — ``_geom`` is then guaranteed to be either an
        # ``ada.geom.Geometry`` wrapper or ``None``.
        self._geom = None
        self._occ_cache = None
        if geom is not None:
            # A raw backend CAD body (the STEP/SAT read path passes one) goes to
            # the transient ``_occ_cache`` slot; ``_geom`` stays an
            # ``ada.geom.Geometry`` or None. Detect via *any* available backend
            # (not just the active one): the OCC OCAF reader hands back a pythonocc
            # TopoDS even when ADAPY_CAD_BACKEND=adacpp, and it must still route to
            # _occ_cache — else solid_geom() does self.geom.geometry on a raw
            # TopoDS_Compound (AttributeError).
            from ada.cad import is_cad_body

            if is_cad_body(geom):
                self._occ_cache = geom
            else:
                self._geom = geom
        self._mass = mass
        if cog is not None and not isinstance(cog, Point):
            cog = Point(*cog)

        self._cog = cog
        if isinstance(material, Material):
            self._material = material
        else:
            self._material = get_material(material)

        self._material.refs.append(self)
        self._bbox = None
        self._ifc_class = ifc_class

    @property
    def mass(self) -> float:
        return self._mass

    @mass.setter
    def mass(self, value: float):
        self._mass = value

    @property
    def cog_abs(self) -> Point:
        """COG in absolute coordinate system"""
        return self.placement.transfom_point_to_absolute(self._cog)

    @property
    def cog(self) -> Point:
        """COG in the local coordinate system"""
        return self._cog

    @cog.setter
    def cog(self, value: Iterable):
        if not isinstance(value, Point):
            value = Point(*value)
        self._cog = value

    @property
    def geom(self) -> Geometry:
        return self._geom

    def bbox(self) -> BoundingBox:
        if self._bbox is None and self.solid_occ() is not None:
            self._bbox = BoundingBox(self)

        return self._bbox

    def solid_trimesh(self) -> trimesh.Trimesh:
        from ada.visit.tessellate import shape_to_tri_mesh

        return shape_to_tri_mesh(self.solid_occ())

    def solid_occ(self) -> ShapeHandle:
        # STEP/SAT-imported shapes hold the OCC body in the
        # transient per-instance ``_occ_cache`` slot — no parametric
        # primitive to round-trip through, the OCC body is the source
        # of truth. Hand it back unchanged when present.
        if self._occ_cache is not None:
            return self._occ_cache

        # Parametric path: delegate to the process-global guid-keyed
        # cache so repeated callers (tessellator, IFC writer, clash
        # check) share one OCC body per object. The cache lives in
        # ``ada.cad.shape_cache`` — see the module docstring for the
        # serialisability rationale (adapy objects must stay
        # picklable, so OCC bodies live in a side cache, not on the
        # object).
        from ada.cad.shape_cache import get_solid_occ

        return get_solid_occ(self)

    def line_geom(self) -> Geometry:
        # A Shape can carry a bare curve geometry (a sectionless SAT wire body, an open
        # wireframe) — no surface/solid to mesh. Hand the curve Geometry to the tessellator's
        # LINE path (glTF line geometry). Surface/solid shapes have no line representation.
        from ada.geom.curves import CURVE_GEOM_TUPLE

        if self.geom is not None and isinstance(self.geom.geometry, CURVE_GEOM_TUPLE):
            return self.geom
        raise NotImplementedError(f"line_geom() not implemented for {self.__class__.__name__}")

    def solid_geom(self) -> Geometry:
        # ``_geom`` is now guaranteed to be an ``ada.geom.Geometry``
        # wrapper or ``None`` (the constructor routes OCC bodies to
        # ``_occ_cache`` instead). Callers that need the OCC body
        # use :meth:`solid_occ` which prefers the cache.
        if self.geom is None:
            raise NotImplementedError(f"solid_geom() not implemented for {self.__class__.__name__}")

        # Carry the Shape's colour onto its Geometry when the wrapper was built
        # without one (SAT/STEP imports pass ``Geometry(i, geom)`` with no colour,
        # so the tessellator — which reads ``geom.color`` — otherwise gets None and
        # renders the body black). ``self.color`` defaults to light-gray, matching
        # what Plate.solid_geom already injects. A colour the geom already carries
        # (e.g. an IFC style) is left untouched.
        if self.geom.color is None and self.color is not None:
            self.geom.color = self.color

        import ada.geom.solids as geo_so
        import ada.geom.surfaces as geo_su
        from ada.geom.booleans import with_operations

        geom = with_operations(self.geom)
        if isinstance(
            geom.geometry,
            (
                geo_su.AdvancedFace,
                geo_su.ClosedShell,
                geo_su.OpenShell,
                geo_su.ConnectedFaceSet,  # the native NGEOM reader's B-rep root form
                geo_su.ShellBasedSurfaceModel,
                geo_su.FaceBasedSurfaceModel,
                geo_su.TriangulatedFaceSet,  # pre-tessellated (IfcTriangulatedFaceSet) — direct mesh path
                geo_su.PolygonalFaceSet,  # IfcPolygonalFaceSet — shared point list + n-gon faces
                geo_so.FacetedBrep,
                geo_so.AdvancedBrep,
                geo_so.Box,
                geo_so.Sphere,
                geo_so.Cylinder,
                geo_so.Cone,
                geo_so.ExtrudedAreaSolid,
                geo_so.ExtrudedAreaSolidTapered,
                geo_so.RevolvedAreaSolid,
                geo_so.FixedReferenceSweptAreaSolid,
                geo_so.SweptDiskSolid,  # pipes/rods (IfcSweptDiskSolid) — OCC + NGEOM builders exist
            ),
        ):

            # Only (re)derive bool_operations from the API-level Shape.booleans when there
            # are any, and after those the geometry has of its own (e.g. IfcBooleanClippingResult
            # cut by a half-space). On a copy: the geometry itself keeps its own cuts only, or
            # they would be added again on the next call.
            if self.booleans:
                operations = [*geom.bool_operations, *(x.operation(self) for x in self.booleans)]
                return replace(geom, bool_operations=operations)

            # In the local system of the shape, like every other object. Consumers that need world coordinates
            # apply the absolute placement of the shape (see BackendGeom.world_matrix).
            return geom
        else:
            raise NotImplementedError(f"solid_geom() not implemented for {self.geom=}")

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if value != self._units:
            if self.metadata.get("ifc_source") is True:
                raise NotImplementedError()

            scale_factor = Units.get_scale_factor(self._units, value)
            self._scale_position(scale_factor)
            if self._geom is not None:
                from ada.geom.scaling import scale_geometry

                # Scale the kernel-free geometry itself, so every consumer of
                # solid_geom() (native exporters, tessellation) sees the new unit,
                # and drop any kernel body built from the old one.
                self._geom = scale_geometry(self._geom, scale_factor)
                self._convert_booleans(value)
            elif self._occ_cache is not None:
                # Only a raw CAD body (no ada.geom tree): scale it with the backend
                # that owns it.
                body = _scale_cad_body(self._occ_cache, scale_factor)
                self._convert_booleans(value)
                self._occ_cache = body

            self._bbox = None
            self._units = value

    def _scale_position(self, scale_factor: float) -> None:
        """What every change of units begins with: where the shape is, and its centre of gravity."""
        self.placement = self.placement.with_scaled_origin(scale_factor)
        if self._cog is not None:
            self._cog = Point(*(c * scale_factor for c in self._cog))

    def _convert_booleans(self, units) -> None:
        """What every change of units ends with: the operands are lengths too, and a body built in the old units,
        or with the cuts in them, must not be served any more."""
        for boolean in self.booleans:
            boolean.units = units
        self._drop_cad_bodies()

    def _drop_cad_bodies(self) -> None:
        """Forget kernel bodies built from the current geometry (the transient slot and
        the process-wide guid-keyed cache)."""
        from ada.cad.shape_cache import invalidate

        self._occ_cache = None
        invalidate(self.guid)

    def loses_geometry_on_pickle(self) -> bool:
        """True if this shape is only a raw backend body: no ``ada.geom`` tree and no parametric form
        of its own to rebuild it from, so pickling (which drops the body) leaves it with no geometry."""
        return self._geom is None and self._occ_cache is not None and type(self).solid_geom is Shape.solid_geom

    def __getstate__(self):
        """Drop transient OCC state when pickling.

        ``_occ_cache`` may hold a ``TopoDS_Shape`` (STEP/SAT import,
        or the cached transform result above) — OCC objects aren't
        picklable, and even when wrapped in some forks they don't
        survive a process boundary cleanly. Callers that need the
        OCC body after unpickling can rebuild it via
        :meth:`solid_occ` from the parametric ``_geom``; raw-OCC
        Shapes lose their geometry on round-trip, which is the
        honest answer (we don't have a serialisable representation
        for arbitrary OCC bodies).
        """
        state = self.__dict__.copy()
        state.pop("_occ_cache", None)
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        # Restore the slot so attribute access doesn't AttributeError
        # before something calls ``solid_occ`` to rebuild.
        self._occ_cache = None

    @property
    def material(self) -> Material:
        return self._material

    @material.setter
    def material(self, value):
        self._material = value

    @property
    def ifc_class(self) -> ShapeTypes:
        return self._ifc_class

    def __repr__(self):
        return f'{self.__class__.__name__}("{self.name}")'


def _scale_cad_body(body, scale_factor: float):
    """``body`` uniformly scaled by the CAD backend that owns it."""
    import numpy as np

    from ada.cad import backend_for_body

    backend = backend_for_body(body)
    if backend is None:
        raise TypeError(f"cannot change the units of a {type(body).__name__}: no CAD backend owns it")
    matrix = np.diag([scale_factor, scale_factor, scale_factor, 1.0])
    return backend.transform(body, matrix)
