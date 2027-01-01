from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Union

import ada.geom.curves as geo_cu
from ada.geom.curves import EdgeLoop, PolyLoop
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point


# STEP AP242 and IFC 4x3
@dataclass(slots=True)
class Plane:
    position: Axis2Placement3D


@dataclass(slots=True)
class CylindricalSurface:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCylindricalSurface.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_cylindrical_surface.html)
    """

    position: Axis2Placement3D
    radius: float


@dataclass(slots=True)
class ConicalSurface:
    """
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_conical_surface.html)

    NOTE: there is **no** ``IfcConicalSurface`` in IFC4 / IFC4x3 — the conical surface only
    exists in STEP AP242 and ACIS SAT. This class is used for STEP/SAT round-trip and OCC build
    (``Geom_ConicalSurface``); it has no direct IFC entity. To express it in IFC it must be
    written as an ``IfcSurfaceOfRevolution`` (a line generatrix revolved about the axis), which
    is not yet implemented — the IFC face-surface writers raise rather than emit a non-existent
    ``IfcConicalSurface``.
    """

    position: Axis2Placement3D
    radius: float
    semi_angle: float  # Cone half-angle in radians


@dataclass(slots=True)
class SphericalSurface:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcSphericalSurface.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_spherical_surface.html)
    """

    position: Axis2Placement3D
    radius: float


@dataclass(slots=True)
class ToroidalSurface:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcToroidalSurface.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_toroidal_surface.html)
    """

    position: Axis2Placement3D
    major_radius: float
    minor_radius: float


class ProfileType(Enum):
    AREA = "area"
    CURVE = "curve"

    @staticmethod
    def from_str(profile_type: str) -> "ProfileType":
        if profile_type.upper() == "AREA":
            return ProfileType.AREA
        elif profile_type.upper() == "CURVE":
            return ProfileType.CURVE
        else:
            raise ValueError(f"Invalid profile type {profile_type}")


@dataclass(slots=True)
class ProfileDef:
    profile_type: ProfileType


@dataclass(slots=True)
class ArbitraryProfileDef(ProfileDef):
    """
    IFC4x3 https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcArbitraryProfileDefWithVoids.htm
    """

    outer_curve: geo_cu.CURVE_GEOM_TYPES
    inner_curves: list[geo_cu.CURVE_GEOM_TYPES] = field(default_factory=list)
    profile_name: str = None


@dataclass(slots=True)
class FaceBound:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcFaceBound.htm)
    """

    bound: Union[PolyLoop, EdgeLoop]
    orientation: bool


@dataclass(slots=True)
class Face:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcFace.htm)
    """

    bounds: list[FaceBound]


@dataclass(slots=True)
class FaceSurface(Face):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcFaceSurface.htm)
    """

    # IfcFaceSurface.FaceSurface / STEP face_surface is any IfcSurface — not just Plane.
    face_surface: "SURFACE_GEOM_TYPES"
    same_sense: bool = True


@dataclass(slots=True)
class ConnectedFaceSet:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcConnectedFaceSet.htm)
    """

    # IfcConnectedFaceSet.CfsFaces is a SET OF IfcFace (faces, not face-bounds).
    cfs_faces: list["Face | FaceSurface"]


@dataclass(slots=True)
class FaceBasedSurfaceModel:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcFaceBasedSurfaceModel.htm)
    """

    fbsm_faces: list[ConnectedFaceSet]


@dataclass(slots=True)
class CurveBoundedPlane:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCurveBoundedPlane.htm)
    """

    basis_surface: Plane
    outer_boundary: geo_cu.CURVE_GEOM_TYPES
    inner_boundaries: list[geo_cu.CURVE_GEOM_TYPES] = field(default_factory=list)


@dataclass(slots=True)
class HalfSpaceSolid:
    base_surface: Plane
    agreement_flag: bool = True


@dataclass(slots=True)
class SurfaceOfLinearExtrusion:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcSurfaceOfLinearExtrusion.htm)
    """

    swept_curve: geo_cu.CURVE_GEOM_TYPES
    position: Axis2Placement3D
    extrusion_direction: Direction
    depth: float


@dataclass(slots=True)
class SurfaceOfRevolution:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcSurfaceOfRevolution.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_surface_of_revolution.html)

    A surface formed by revolving a generatrix curve about an axis. Note: the IFC entity types
    ``SweptCurve`` as an ``IfcProfileDef`` (the generatrix wrapped in an open profile) — adapy
    models the generatrix directly as a curve and wraps/unwraps the profile on write/read.
    """

    swept_curve: geo_cu.CURVE_GEOM_TYPES
    axis_position: Axis1Placement
    position: Axis2Placement3D = None


@dataclass(slots=True)
class RectangularTrimmedSurface:
    """STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_rectangular_trimmed_surface.html

    A basis surface trimmed to a rectangular region of its (u, v) parameter space.
    """

    basis_surface: "SURFACE_GEOM_TYPES"
    u1: float
    u2: float
    v1: float
    v2: float
    usense: bool = True
    vsense: bool = True


@dataclass(slots=True)
class OffsetSurface:
    """STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_offset_surface.html

    A surface offset from ``basis_surface`` by ``distance`` along its normal.
    """

    basis_surface: "SURFACE_GEOM_TYPES"
    distance: float
    self_intersect: bool = False


@dataclass(slots=True)
class PointOnSurface:
    """STEP AP242 t_point_on_surface — a point at (u, v) on a basis surface."""

    basis_surface: "SURFACE_GEOM_TYPES"
    u: float
    v: float


@dataclass(slots=True)
class RectangularCompositeSurface:
    """STEP AP242 t_rectangular_composite_surface — a grid of surface patches.

    ``segments`` is a row-major grid of basis surfaces (surface_patch.parent_surface).
    """

    segments: list


@dataclass(slots=True)
class IShapeProfileDef(ProfileDef):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcIShapeProfileDef.htm)
    """

    overall_width: float
    overall_depth: float
    web_thickness: float
    flange_thickness: float
    fillet_radius: float
    flange_edge_radius: float
    flange_slope: float


@dataclass(slots=True)
class TShapeProfileDef(ProfileDef):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcTShapeProfileDef.htm)
    """

    depth: float
    flange_width: float
    web_thickness: float
    flange_thickness: float
    fillet_radius: float
    flange_edge_radius: float
    web_edge_radius: float
    web_slope: float
    flange_slope: float


@dataclass(slots=True)
class CircleProfileDef(ProfileDef):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCircleProfileDef.htm)
    """

    radius: float


@dataclass(slots=True)
class TriangulatedFaceSet:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcTriangulatedFaceSet.htm)

    ``closed`` is what the source says: True that the triangles bound a body, False that they do not, None nothing.
    A CAD backend builds a solid of one that says so and is (:func:`ada.geom.face_sets.closed_bodies`), else a surface.
    ``precision`` is the distance, in the unit of the coordinates, below which the source holds two points for one.
    """

    coordinates: list[Point]
    normals: list[Direction]
    indices: list[int]
    closed: bool | None = None
    precision: float | None = None


@dataclass(slots=True)
class PolygonalFaceSet:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcPolygonalFaceSet.htm)

    The compact sibling of :class:`TriangulatedFaceSet`: an indexed mesh whose faces are
    arbitrary planar polygons (n-gons) rather than triangles. Each face is a list of 1-based
    indices into the shared ``coordinates`` list (matching IFC's ``IfcIndexedPolygonalFace``).

    ``closed`` and ``precision`` are those of :class:`TriangulatedFaceSet`. ``holes`` has the loops cut out of a face,
    by the position of the face in ``faces`` (``IfcIndexedPolygonalFaceWithVoids``); None when no face has one.
    """

    coordinates: list[Point]
    faces: list[list[int]]
    closed: bool | None = True
    holes: dict[int, list[list[int]]] | None = None
    precision: float | None = None


@dataclass(slots=True)
class RectangleProfileDef(ProfileDef):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcRectangleProfileDef.htm)
    """

    x_dim: float
    y_dim: float


class BSplineSurfaceForm(Enum):
    PLANE_SURF = "PLANE_SURF"
    CYLINDRICAL_SURF = "CYLINDRICAL_SURF"
    CONICAL_SURF = "CONICAL_SURF"
    SPHERICAL_SURF = "SPHERICAL_SURF"
    TOROIDAL_SURF = "TOROIDAL_SURF"
    SURF_OF_REVOLUTION = "SURF_OF_REVOLUTION"
    RULED_SURF = "RULED_SURF"
    GENERALISED_CONE = "GENERALISED_CONE"
    QUADRIC_SURF = "QUADRIC_SURF"
    SURF_OF_LINEAR_EXTRUSION = "SURF_OF_LINEAR_EXTRUSION"
    UNSPECIFIED = "UNSPECIFIED"

    @staticmethod
    def from_str(value: str) -> BSplineSurfaceForm:
        return BSplineSurfaceForm(value)


@dataclass(slots=True)
class BSplineSurface:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcBSplineSurface.htm)
    """

    u_degree: int
    v_degree: int
    control_points_list: list[list[Point]]
    surface_form: BSplineSurfaceForm
    u_closed: bool
    v_closed: bool
    self_intersect: bool


@dataclass(slots=True)
class BSplineSurfaceWithKnots(BSplineSurface):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcBSplineSurfaceWithKnots.htm)
    """

    u_multiplicities: list[int]
    v_multiplicities: list[int]
    u_knots: list[float]
    v_knots: list[float]
    knot_spec: geo_cu.KnotType

    def get_num_u_control_points(self) -> int:
        return len(self.control_points_list)

    def get_num_v_control_points(self) -> int:
        return len(self.control_points_list[0])

    def to_json(self):
        return {
            "u_degree": self.u_degree,
            "v_degree": self.v_degree,
            "control_points_list": [[(p.x, p.y, p.z) for p in row] for row in self.control_points_list],
            "surface_form": self.surface_form.value,
            "u_closed": self.u_closed,
            "v_closed": self.v_closed,
            "self_intersect": self.self_intersect,
            "u_multiplicities": self.u_multiplicities,
            "v_multiplicities": self.v_multiplicities,
            "u_knots": self.u_knots,
            "v_knots": self.v_knots,
            "knot_spec": self.knot_spec.value,
        }


@dataclass(slots=True)
class RationalBSplineSurfaceWithKnots(BSplineSurfaceWithKnots):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcRationalBSplineSurfaceWithKnots.htm)
    """

    weights_data: list[list[float]]


@dataclass(slots=True)
class ClosedShell:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcClosedShell.htm)
    """

    cfs_faces: list[Face | FaceSurface | Plane]


@dataclass(slots=True)
class OpenShell:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcClosedShell.htm)
    """

    cfs_faces: list[Face | FaceSurface | Plane]


@dataclass(slots=True)
class AdvancedFace:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcAdvancedFace.htm)
    """

    bounds: list[FaceBound]
    face_surface: Union[
        Plane,
        CylindricalSurface,
        ConicalSurface,
        SphericalSurface,
        ToroidalSurface,
        ArbitraryProfileDef,
        CircleProfileDef,
        RectangleProfileDef,
        BSplineSurface,
        BSplineSurfaceWithKnots,
        RationalBSplineSurfaceWithKnots,
    ]
    same_sense: bool = True


@dataclass(slots=True)
class WireFilledFace:
    """A face defined only by its boundary wire — filled by OCC.

    Used when the underlying ACIS surface is unrecoverable (typically a
    procedural exppc-wrapped surface the SAT reader can't synthesise),
    but the wire's 3D edge curves are exact. Downstream OCC translation
    uses ``BRepOffsetAPI_MakeFilling`` to interpolate a smooth surface
    through the boundary edges. Boundary is faithful to the original
    SAT data; the filling is a G1/G2-smooth approximation of whatever
    surface the wire was originally trimmed from.
    """

    bounds: list[FaceBound]


@dataclass(slots=True)
class ShellBasedSurfaceModel:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcShellBasedSurfaceModel.htm)
    """

    sbsm_boundary: list[ClosedShell | OpenShell]


SURFACE_GEOM_TYPES = Union[
    Plane,
    CylindricalSurface,
    ConicalSurface,
    SphericalSurface,
    ToroidalSurface,
    ArbitraryProfileDef,
    FaceBasedSurfaceModel,
    CurveBoundedPlane,
    IShapeProfileDef,
    TShapeProfileDef,
    TriangulatedFaceSet,
    PolygonalFaceSet,
    CircleProfileDef,
    RectangleProfileDef,
    AdvancedFace,
    BSplineSurfaceWithKnots,
    RationalBSplineSurfaceWithKnots,
    SurfaceOfLinearExtrusion,
    SurfaceOfRevolution,
    RectangularTrimmedSurface,
    OffsetSurface,
    PointOnSurface,
    RectangularCompositeSurface,
    ClosedShell,
]
