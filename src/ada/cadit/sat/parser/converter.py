"""
ACIS to ADA Converter

Converts parsed ACIS entities to adapy's internal geometry representations
based on the STEP standard.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import ada.geom.curves as geo_cu
import ada.geom.surfaces as geo_su
from ada import Direction, Point
from ada.cadit.sat.parser.acis_entities import (
    AcisBody,
    AcisCoedge,
    AcisConeSurface,
    AcisCylinderSurface,
    AcisEdge,
    AcisEllipseCurve,
    AcisFace,
    AcisIntcurveCurve,
    AcisLoop,
    AcisLump,
    AcisPCurve,
    AcisPlaneSurface,
    AcisPoint,
    AcisShell,
    AcisSphereSurface,
    AcisSplineSurface,
    AcisStraightCurve,
    AcisTorusSurface,
    AcisVertex,
    AcisWire,
)
from ada.cadit.sat.parser.parser import AcisSatParser
from ada.cadit.sat.read.bsplinecurves import create_2d_pcurve_from_acis_pcurve
from ada.config import logger
from ada.geom.curves import KnotType
from ada.geom.placement import Axis2Placement3D


def _bound_is_degenerate(bound: geo_su.FaceBound) -> bool:
    """True when every edge in the bound's loop is a zero-length straight edge —
    an ACIS vertex/marker loop, not real face boundary geometry."""
    edges = getattr(bound.bound, "edge_list", None) or []
    if not edges:
        return True
    for oriented in edges:
        e = getattr(oriented, "edge_element", oriented)
        g = getattr(e, "edge_geometry", None)
        if g is not None and not isinstance(g, geo_cu.Line):
            return False  # curved edge: start == end can be a legitimate seam
        s = getattr(e, "start", None)
        t = getattr(e, "end", None)
        s = getattr(s, "vertex_geometry", s)
        t = getattr(t, "vertex_geometry", t)
        if s is None or t is None:
            return False  # can't judge — keep the face
        if sum((float(a) - float(b)) ** 2 for a, b in zip(s, t)) > 1e-18:
            return False
    return True


class AcisToAdaConverter:
    """
    Converter for transforming ACIS entities to adapy geometry representations.

    This converter uses the parsed ACIS entities and transforms them into
    the internal geometry classes used by adapy, which are based on the STEP standard.
    """

    def __init__(self, parser: AcisSatParser):
        """
        Initialize converter with a parsed SAT file.

        Args:
            parser: AcisSatParser instance with parsed entities
        """
        self.parser = parser
        self.entities = parser.entities
        self._converted_cache: Dict[int, any] = {}
        # A file of several ACIS bodies: each body's references resolve in its own entities, so each is
        # converted by a converter of its own and the results are joined.
        self._body_converters = [AcisToAdaConverter(p) for p in getattr(parser, "body_parsers", None) or []]

    def convert_all_faces(self) -> List[Tuple[str, geo_su.SURFACE_GEOM_TYPES]]:
        """
        Convert all faces in the ACIS model to adapy geometry.

        Returns:
            List of (face_name, geometry) tuples
        """
        if self._body_converters:
            return [r for c in self._body_converters for r in c.convert_all_faces()]
        results = []
        faces = self.parser.get_faces()

        logger.info(f"Converting {len(faces)} faces from ACIS to adapy geometry")

        for face in faces:
            try:
                name = self._get_face_name(face)
                geometry = self.convert_face(face)
                if geometry:
                    results.append((name, geometry))
            except Exception as e:
                logger.warning(f"Failed to convert face {face.index}: {e}")

        return results

    def convert_face(self, face: AcisFace) -> Optional[geo_su.SURFACE_GEOM_TYPES]:
        """
        Convert an ACIS face to adapy surface geometry.

        Args:
            face: AcisFace entity

        Returns:
            AdvancedFace, ClosedShell, or other surface geometry
        """
        # Get the surface geometry
        surface = self.convert_surface(face.surface_ref)
        if not surface:
            return None

        # Get the face bounds (loops)
        bounds = self.convert_face_bounds(face)
        if not bounds:
            logger.warning(f"Face {face.index} has no bounds")
            return None

        # SESAM SAT marker faces: a "face" whose every loop collapses to zero-length
        # line edges (a vertex loop artifact, no area). Building it downstream aborts
        # the whole solid (OCCT StdFail_NotDone on the boundary wire) — drop it here.
        # Only zero-length LINE edges count as degenerate: a closed-curve seam edge
        # (full circle/spline) legitimately has start == end.
        if all(_bound_is_degenerate(b) for b in bounds):
            logger.debug(f"Face {face.index}: all loops degenerate (marker/vertex loop); skipping")
            return None

        # Create AdvancedFace for all surface types
        # AdvancedFace supports Plane, CylindricalSurface, ConicalSurface, SphericalSurface,
        # ToroidalSurface, and BSpline surfaces
        return geo_su.AdvancedFace(bounds=bounds, face_surface=surface, same_sense=True)

    def convert_face_bounds(self, face: AcisFace) -> List[geo_su.FaceBound]:
        """
        Convert face loops to FaceBound objects.

        Args:
            face: AcisFace entity

        Returns:
            List of FaceBound objects
        """
        bounds = []
        visited_loops = set()

        # Start with the first loop
        loop_ref = face.loop_ref
        if not loop_ref:
            return bounds

        # Process all loops in the chain
        while loop_ref and loop_ref not in visited_loops:
            visited_loops.add(loop_ref)
            loop = self.entities.get(loop_ref)
            if not loop:
                break

            # Check if it's an AcisLoop instance
            if not isinstance(loop, AcisLoop):
                logger.warning(f"Expected AcisLoop but got {type(loop)}")
                break

            # Convert the loop to edge list
            edges = self.convert_loop_to_edges(loop)
            if edges:
                edge_loop = geo_cu.EdgeLoop(edges)
                # First loop is outer boundary (orientation=True), rest are holes (orientation=False)
                orientation = len(bounds) == 0
                bounds.append(geo_su.FaceBound(bound=edge_loop, orientation=orientation))

            # Move to next loop in chain
            loop_ref = loop.next_loop_ref if hasattr(loop, "next_loop_ref") else None

        return bounds

    def convert_loop_to_edges(self, loop: AcisLoop) -> List[geo_cu.OrientedEdge]:
        """
        Convert an ACIS loop to a list of oriented edges.

        Args:
            loop: AcisLoop entity

        Returns:
            List of OrientedEdge objects
        """
        edges = []

        # Start with the first coedge
        coedge_ref = loop.coedge_ref
        if not coedge_ref:
            return edges

        first_coedge_ref = coedge_ref
        visited = set()

        # Follow the coedge chain
        while coedge_ref and coedge_ref not in visited:
            visited.add(coedge_ref)
            coedge = self.entities.get(coedge_ref)
            if not coedge:
                break

            # Convert the coedge to an oriented edge
            oriented_edge = self.convert_coedge(coedge)
            if oriented_edge:
                edges.append(oriented_edge)

            # Move to next coedge
            coedge_ref = coedge.next_coedge_ref

            # Check if we've completed the loop
            if coedge_ref == first_coedge_ref:
                break

        return edges

    def convert_coedge(self, coedge: AcisCoedge) -> Optional[geo_cu.OrientedEdge]:
        """
        Convert an ACIS coedge to an OrientedEdge.

        Args:
            coedge: AcisCoedge entity

        Returns:
            OrientedEdge object
        """
        # Get the underlying edge
        edge = self.entities.get(coedge.edge_ref)
        if not edge:
            return None

        # Get the vertices
        start_vertex = self.entities.get(edge.start_vertex_ref)
        end_vertex = self.entities.get(edge.end_vertex_ref)

        if start_vertex is None or end_vertex is None:
            return None

        # Check if vertices are AcisVertex instances
        if not isinstance(start_vertex, AcisVertex) or not isinstance(end_vertex, AcisVertex):
            return None

        # Convert vertices to points
        p1 = self.convert_vertex(start_vertex)
        p2 = self.convert_vertex(end_vertex)

        if p1 is None or p2 is None:
            return None

        # Flip points if coedge is reversed
        if coedge.sense.value == "reversed":
            p1, p2 = p2, p1

        # Get the curve geometry
        curve = self.convert_curve(edge.curve_ref)
        if not curve:
            # Fallback to straight line
            curve = geo_cu.Line(p1, Direction(p2 - p1))

        # Create edge curve
        # If edge and coedge have the same sense (both forward or both reversed),
        # then the edge curve (defined by p1->p2) aligns with the underlying curve geometry direction.
        # p1 and p2 are already swapped if coedge is reversed.
        # So p1->p2 represents the Loop direction.
        # If Edge is Forward, Curve matches VertexStart->VertexEnd.
        # If Coedge is Forward, p1=VertexStart, p2=VertexEnd. So Curve matches p1->p2. (SameSense=True).
        # If Coedge is Reversed, p1=VertexEnd, p2=VertexStart. So Curve matches p2->p1. (SameSense=False).
        # If Edge is Reversed, Curve matches VertexEnd->VertexStart.
        # If Coedge is Forward, p1=VertexStart, p2=VertexEnd. So Curve matches p2->p1. (SameSense=False).
        # If Coedge is Reversed, p1=VertexEnd, p2=VertexStart. So Curve matches p1->p2. (SameSense=True).

        is_edge_fwd = edge.sense.value == "forward"
        is_coedge_fwd = coedge.sense.value == "forward"
        same_sense = is_edge_fwd == is_coedge_fwd

        edge_curve = geo_cu.EdgeCurve(start=p1, end=p2, edge_geometry=curve, same_sense=same_sense)

        # Determine orientation
        # If edge and coedge agree (SameSense=True), then OrientedEdge follows EdgeCurve.
        # EdgeCurve follows p1->p2.
        # If SameSense=True, Curve follows p1->p2.
        # If SameSense=False, Curve follows p2->p1.

        # Standard: OrientedEdge orientation is True if it follows underlying EdgeCurve direction.
        # EdgeCurve direction is defined as p1->p2.
        # So OrientedEdge(start=p1, end=p2, ..., orientation=True) traverses p1->p2.
        # OrientedEdge(start=p1, end=p2, ..., orientation=False) traverses p2->p1.

        # But we want to traverse p1->p2 (Loop direction).
        # So we should use orientation=True?

        # Wait, if SameSense=False (Edge opposes Curve).
        # And we want p1->p2.
        # If we create EdgeCurve(p1, p2, SameSense=False).
        # This means EdgeCurve traverses p1->p2 (Topology), but Curve is p2->p1 (Geometry).
        # If we wrap it in OrientedEdge(orientation=True).
        # It traverses p1->p2.

        # If we create EdgeCurve(p2, p1, SameSense=True).
        # This means EdgeCurve traverses p2->p1 (Topology), and Curve is p2->p1 (Geometry).
        # If we want p1->p2.
        # We wrap in OrientedEdge(orientation=False).

        # The adapy EdgeCurve(start, end) seems to define the topological edge p1->p2.
        # So if we always define start=p1, end=p2.
        # Then OrientedEdge should always be True (to use p1->p2).

        # BUT, earlier analysis of STEP showed Orientation=REVERSED.
        # This implies STEP constructed the edge using p2->p1?
        # Or STEP constructed p1->p2 and used REVERSED?
        # If p1->p2 is used Reversed, it traverses p2->p1.
        # But Loop needs p1->p2.
        # This means STEP constructed Edge as p2->p1.
        # And Reversed it to get p1->p2.

        # In my case, p2 corresponds to u_min (0) [Bottom].
        # p1 corresponds to u_max (11.56) [Top].
        # Curve is Bottom->Top.
        # So "Natural" Edge is Bottom->Top (p2->p1).
        # So we should construct EdgeCurve(start=p2, end=p1, same_sense=True).
        # And use it with Orientation=False (to get p1->p2).

        # Currently I construct EdgeCurve(start=p1, end=p2, same_sense=False).
        # This attempts to define an Edge that goes Top->Bottom, opposing Curve.
        # Does make_edge_from_edge support this?
        # It projects p1 -> u_max, p2 -> u_min.
        # MakeEdge(curve, u_max, u_min).
        # This might fail or produce p2->p1 (Forward).
        # If it produces p2->p1.
        # And I return OrientedEdge(orientation=True).
        # Then I get p2->p1.
        # But I need p1->p2.
        # So I need Orientation=False.

        # So: If I use p1 (u_max) and p2 (u_min).
        # MakeEdge creates p2->p1.
        # I need p1->p2.
        # So I need Orientation=False.

        # When does this happen?
        # When p1 is u_max. i.e. SameSense=False.

        # So if SameSense=False -> Orientation=False.
        # If SameSense=True -> Orientation=True.

        # A closed edge has one point for both ends, so nothing but the two flags says which way it runs. Its
        # EdgeCurve has the loop's direction already, and orientation False would turn it round a second time.
        orientation = same_sense or all(abs(float(a) - float(b)) <= 1e-6 for a, b in zip(p1, p2))

        # Resolve the per-coedge UV-space p-curve when the SAT file
        # provides one. Carrying it through avoids the lossy reproject-
        # and-fit step that crashes on near-singular surface points.
        pcurve = self._resolve_coedge_pcurve(coedge)

        return geo_cu.OrientedEdge(
            start=p1,
            end=p2,
            edge_element=edge_curve,
            orientation=orientation,
            pcurve=pcurve,
        )

    def _resolve_coedge_pcurve(self, coedge: AcisCoedge) -> Optional[geo_cu.Pcurve2dBSpline]:
        if not coedge.pcurve_ref:
            return None
        ent = self.entities.get(coedge.pcurve_ref)
        if not isinstance(ent, AcisPCurve):
            return None
        try:
            return create_2d_pcurve_from_acis_pcurve(ent)
        except Exception as ex:
            logger.debug("pcurve %s not usable: %s", coedge.pcurve_ref, ex)
            return None

    def convert_vertex(self, vertex: AcisVertex) -> Optional[Point]:
        """
        Convert an ACIS vertex to a Point.

        Args:
            vertex: AcisVertex entity

        Returns:
            Point object
        """
        if not vertex.point_ref:
            return None

        point = self.entities.get(vertex.point_ref)
        if not isinstance(point, AcisPoint):
            return None

        return Point(point.x, point.y, point.z)

    def convert_curve(self, curve_ref: Optional[int]) -> Optional[geo_cu.CURVE_GEOM_TYPES]:
        """
        Convert an ACIS curve to adapy curve geometry.

        Args:
            curve_ref: Reference to curve entity

        Returns:
            Curve geometry object (Line, Circle, BSpline, etc.)
        """
        if not curve_ref:
            return None

        curve = self.entities.get(curve_ref)
        if not curve:
            return None

        if isinstance(curve, AcisStraightCurve):
            return self.convert_straight_curve(curve)
        elif isinstance(curve, AcisEllipseCurve):
            return self.convert_ellipse_curve(curve)
        elif isinstance(curve, AcisIntcurveCurve):
            return self.convert_intcurve_curve(curve)
        else:
            logger.warning(f"Unsupported curve type: {curve.entity_type}")
            return None

    def convert_straight_curve(self, curve: AcisStraightCurve) -> geo_cu.Line:
        """Convert ACIS straight curve to Line."""
        pnt = Point(*curve.origin)
        dir = Direction(*curve.direction)
        return geo_cu.Line(pnt, dir)

    def convert_ellipse_curve(self, curve: AcisEllipseCurve) -> geo_cu.Circle | geo_cu.Ellipse:
        """Convert ACIS ellipse curve to Circle or Ellipse."""
        center = Point(*curve.center)
        normal = Direction(*curve.normal).get_normalized()
        major_axis_vec = Direction(*curve.major_axis)

        semi_axis1 = major_axis_vec.get_length()
        semi_axis2 = semi_axis1 * curve.radius_ratio

        ref_direction = major_axis_vec.get_normalized()

        position = Axis2Placement3D(location=center, axis=normal, ref_direction=ref_direction)

        # If radius_ratio is 1.0, it's a circle
        if abs(curve.radius_ratio - 1.0) < 1e-9:
            return geo_cu.Circle(position, semi_axis1)
        else:
            return geo_cu.Ellipse(position, semi_axis1, semi_axis2)

    def convert_intcurve_curve(self, curve: AcisIntcurveCurve) -> Optional[geo_cu.BSplineCurveWithKnots]:
        """Convert ACIS intcurve (B-spline) to BSplineCurveWithKnots."""
        if not curve.spline_data:
            return None

        spline_data = curve.spline_data

        # Validate and convert control points to Point objects
        control_points = []
        for cp in spline_data.control_points:
            # Ensure cp is a list/array with at least 3 elements
            if not isinstance(cp, (list, tuple)) or len(cp) < 3:
                logger.warning(
                    f"Invalid control point format: {cp} for curve idx {curve.index}. Expected list with at least 3 coordinates."
                )
                return None
            control_points.append(Point(cp[0], cp[1], cp[2]))

        if not control_points:
            return None

        # Calculate multiplicities from knots
        # For ACIS format, multiplicities are already provided
        knot_multiplicities = [int(m) for m in spline_data.knot_multiplicities]

        # ACIS Fix: For open B-splines, ACIS may store end multiplicities as `degree`
        # but OCC/STEP requires them to be `degree + 1` for clamped curves.
        # Check if this is an open curve that needs adjustment.
        n_poles = len(control_points)
        degree = spline_data.degree
        sum_mults = sum(knot_multiplicities)
        expected_sum = n_poles + degree + 1

        if sum_mults != expected_sum and len(knot_multiplicities) >= 2:
            # Likely needs adjustment for open curve
            # Increase first and last multiplicity by 1
            logger.debug(
                f"Adjusting ACIS knot multiplicities from {knot_multiplicities} "
                f"(sum={sum_mults}) to match OCC convention (expected sum={expected_sum})"
            )
            knot_multiplicities = knot_multiplicities.copy()
            knot_multiplicities[0] += 1
            knot_multiplicities[-1] += 1
            logger.debug(f"Adjusted multiplicities: {knot_multiplicities} (sum={sum(knot_multiplicities)})")

        # Determine if it's rational
        is_rational = any(isinstance(cp, (list, tuple)) and len(cp) > 3 for cp in spline_data.control_points)

        if is_rational:
            weights = [
                cp[3] if isinstance(cp, (list, tuple)) and len(cp) > 3 else 1.0 for cp in spline_data.control_points
            ]
            return geo_cu.RationalBSplineCurveWithKnots(
                degree=spline_data.degree,
                control_points_list=control_points,
                curve_form=geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
                closed_curve=False,
                self_intersect=False,
                knot_multiplicities=knot_multiplicities,
                knots=spline_data.knots,
                knot_spec=KnotType.UNSPECIFIED,
                weights_data=weights,
            )
        else:
            return geo_cu.BSplineCurveWithKnots(
                degree=spline_data.degree,
                control_points_list=control_points,
                curve_form=geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
                closed_curve=False,
                self_intersect=False,
                knot_multiplicities=knot_multiplicities,
                knots=spline_data.knots,
                knot_spec=KnotType.UNSPECIFIED,
            )

    def convert_surface(self, surface_ref: Optional[int]) -> Optional[geo_su.SURFACE_GEOM_TYPES]:
        """
        Convert an ACIS surface to adapy surface geometry.

        Args:
            surface_ref: Reference to surface entity

        Returns:
            Surface geometry object (Plane, BSplineSurface, etc.)
        """
        if not surface_ref:
            return None

        surface = self.entities.get(surface_ref)
        if not surface:
            return None

        if isinstance(surface, AcisPlaneSurface):
            return self.convert_plane_surface(surface)
        elif isinstance(surface, AcisSplineSurface):
            return self.convert_spline_surface(surface)
        elif isinstance(surface, AcisCylinderSurface):
            return self.convert_cylinder_surface(surface)
        elif isinstance(surface, AcisConeSurface):
            return self.convert_cone_surface(surface)
        elif isinstance(surface, AcisSphereSurface):
            return self.convert_sphere_surface(surface)
        elif isinstance(surface, AcisTorusSurface):
            return self.convert_torus_surface(surface)
        else:
            logger.warning(f"Unsupported surface type: {surface.entity_type}")
            return None

    def convert_plane_surface(self, surface: AcisPlaneSurface) -> geo_su.Plane:
        """Convert ACIS plane surface to Plane."""
        origin = Point(*surface.origin)
        normal = Direction(*surface.normal).get_normalized()
        u_direction = Direction(*surface.u_direction).get_normalized()

        position = Axis2Placement3D(location=origin, axis=normal, ref_direction=u_direction)

        return geo_su.Plane(position=position)

    def convert_spline_surface(
        self, surface: AcisSplineSurface
    ) -> Optional[geo_su.BSplineSurfaceWithKnots | geo_su.RationalBSplineSurfaceWithKnots]:
        """Convert ACIS spline surface to BSplineSurfaceWithKnots."""
        if not surface.spline_data:
            return None

        spline_data = surface.spline_data

        # Determine if it's rational
        is_rational = any(len(v_point) > 3 for u_row in spline_data.control_points for v_point in u_row)

        # Convert control points to Point objects
        control_points_list = []
        weights_data = [] if is_rational else None

        for u_row in spline_data.control_points:
            row = []
            w_row = [] if is_rational else None
            for v_point in u_row:
                if is_rational:
                    w = v_point[3] if len(v_point) > 3 else 1.0
                    # ACIS SAT stores control points as (x, y, z, w) where x,y,z are Euclidean coordinates.
                    # We do NOT need to divide by w.
                    x = v_point[0]
                    y = v_point[1]
                    z = v_point[2]
                    row.append(Point(x, y, z))
                    w_row.append(w)
                else:
                    if len(v_point) >= 3:
                        row.append(Point(*v_point[:3]))

            if row:
                control_points_list.append(row)
                if is_rational:
                    weights_data.append(w_row)

        if not control_points_list:
            return None

        # Calculate multiplicities
        u_mult = [int(m) for m in spline_data.u_knot_multiplicities]
        v_mult = [int(m) for m in spline_data.v_knot_multiplicities]

        # Adjust multiplicities for OCC/IFC compatibility if needed
        # OCC typically expects degree+1 at ends for clamped curves/surfaces
        if u_mult and u_mult[0] == spline_data.u_degree:
            u_mult[0] += 1
        if u_mult and u_mult[-1] == spline_data.u_degree:
            u_mult[-1] += 1

        if v_mult and v_mult[0] == spline_data.v_degree:
            v_mult[0] += 1
        if v_mult and v_mult[-1] == spline_data.v_degree:
            v_mult[-1] += 1

        if is_rational:
            return geo_su.RationalBSplineSurfaceWithKnots(
                u_degree=spline_data.u_degree,
                v_degree=spline_data.v_degree,
                control_points_list=control_points_list,
                surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
                u_closed=False,
                v_closed=False,
                self_intersect=False,
                u_multiplicities=u_mult,
                v_multiplicities=v_mult,
                u_knots=spline_data.u_knots,
                v_knots=spline_data.v_knots,
                knot_spec=KnotType.UNSPECIFIED,
                weights_data=weights_data,
            )
        else:
            return geo_su.BSplineSurfaceWithKnots(
                u_degree=spline_data.u_degree,
                v_degree=spline_data.v_degree,
                control_points_list=control_points_list,
                surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
                u_closed=False,
                v_closed=False,
                self_intersect=False,
                u_multiplicities=u_mult,
                v_multiplicities=v_mult,
                u_knots=spline_data.u_knots,
                v_knots=spline_data.v_knots,
                knot_spec=KnotType.UNSPECIFIED,
            )

    def convert_cylinder_surface(self, surface: AcisCylinderSurface) -> geo_su.CylindricalSurface:
        """
        Convert ACIS cylinder surface to adapy CylindricalSurface.

        Args:
            surface: AcisCylinderSurface entity

        Returns:
            CylindricalSurface object
        """
        origin = Point(*surface.origin)
        axis = Direction(*surface.axis).get_normalized()
        major_axis = Direction(*surface.major_axis).get_normalized()

        position = Axis2Placement3D(location=origin, axis=axis, ref_direction=major_axis)

        return geo_su.CylindricalSurface(position=position, radius=surface.radius)

    def convert_cone_surface(self, surface: AcisConeSurface) -> geo_su.ConicalSurface:
        """
        Convert ACIS cone surface to adapy ConicalSurface.

        Args:
            surface: AcisConeSurface entity

        Returns:
            ConicalSurface object
        """
        import math

        origin = Point(*surface.origin)
        axis = Direction(*surface.axis).get_normalized()
        major_axis = Direction(*surface.major_axis).get_normalized()

        position = Axis2Placement3D(location=origin, axis=axis, ref_direction=major_axis)

        # Calculate semi-angle from sine and cosine
        # ACIS stores sine_angle and cosine_angle
        semi_angle = math.atan2(surface.sine_angle, surface.cosine_angle)

        # Calculate radius at the apex (base radius)
        # For ACIS, the major_axis length gives the radius at the origin
        radius = Direction(*surface.major_axis).get_length()

        return geo_su.ConicalSurface(position=position, radius=radius, semi_angle=semi_angle)

    def convert_sphere_surface(self, surface: AcisSphereSurface) -> geo_su.SphericalSurface:
        """
        Convert ACIS sphere surface to adapy SphericalSurface.

        Args:
            surface: AcisSphereSurface entity

        Returns:
            SphericalSurface object
        """
        center = Point(*surface.center)
        pole = Direction(*surface.pole).get_normalized()
        equator = Direction(*surface.equator).get_normalized()

        position = Axis2Placement3D(location=center, axis=pole, ref_direction=equator)

        return geo_su.SphericalSurface(position=position, radius=surface.radius)

    def convert_torus_surface(self, surface: AcisTorusSurface) -> geo_su.ToroidalSurface:
        """
        Convert ACIS torus surface to adapy ToroidalSurface.

        Args:
            surface: AcisTorusSurface entity

        Returns:
            ToroidalSurface object
        """
        center = Point(*surface.center)
        axis = Direction(*surface.axis).get_normalized()
        major_axis = Direction(*surface.major_axis).get_normalized()

        position = Axis2Placement3D(location=center, axis=axis, ref_direction=major_axis)

        return geo_su.ToroidalSurface(
            position=position, major_radius=surface.major_radius, minor_radius=surface.minor_radius
        )

    def convert_all_bodies(self) -> List[Tuple[str, List[geo_su.SURFACE_GEOM_TYPES]]]:
        """
        Convert all bodies in the ACIS model to adapy geometry organized by body.

        Returns:
            List of (body_name, [geometries]) tuples
        """
        if self._body_converters:
            return [r for c in self._body_converters for r in c.convert_all_bodies()]
        results = []
        bodies = self.parser.get_bodies()

        logger.info(f"Converting {len(bodies)} bodies from ACIS to adapy geometry")

        for body in bodies:
            try:
                name = self._get_body_name(body)
                geometries = self.convert_body(body)
                if geometries:
                    results.append((name, geometries))
            except Exception as e:  # noqa: BLE001 - one bad body must not abort the import, but is reported
                self._report_dropped_body(body, "ACIS body", e)

        return results

    def _report_dropped_body(self, body: AcisBody, keyword: str, exc: Exception) -> None:
        """Record a body that could not be converted (logged, and collected by a conversion report)."""
        from ada.fem.formats import conversion_report

        try:
            name = self._get_body_name(body)
        except Exception:  # noqa: BLE001 - the name lookup may be what failed
            name = f"body {body.index}"
        conversion_report.current().omitted(
            "ACIS reader",
            keyword,
            name,
            f"body {body.index} dropped: {type(exc).__name__}: {exc}",
            body_index=body.index,
        )

    def convert_body(self, body: AcisBody) -> List[geo_su.SURFACE_GEOM_TYPES]:
        """
        Convert an ACIS body to a list of adapy geometries.

        Args:
            body: AcisBody entity

        Returns:
            List of surface geometries
        """
        geometries = []

        # Process all lumps in the body
        lump_ref = body.lump_ref

        # Fallback for some ACIS versions where lump is parsed as wire (index shift)
        if lump_ref is None and body.wire_ref is not None:
            wire_entity = self.entities.get(body.wire_ref)
            if isinstance(wire_entity, AcisLump):
                lump_ref = body.wire_ref

        while lump_ref:
            lump = self.entities.get(lump_ref)
            if not lump or not isinstance(lump, AcisLump):
                break

            # Process all shells in the lump
            shell_ref = lump.shell_ref
            while shell_ref:
                shell = self.entities.get(shell_ref)
                if not shell or not isinstance(shell, AcisShell):
                    break

                # Convert shell to geometry
                shell_geom = self.convert_shell(shell)
                if shell_geom:
                    geometries.append(shell_geom)

                # Move to next shell
                shell_ref = shell.next_shell_ref if hasattr(shell, "next_shell_ref") else None

            # Move to next lump
            lump_ref = lump.next_lump_ref if hasattr(lump, "next_lump_ref") else None

        return geometries

    def convert_all_wire_bodies(self) -> List[Tuple[str, List[geo_cu.CURVE_GEOM_TYPES]]]:
        """Extract wire (sectionless) bodies as curve geometries.

        ACIS stores beam centerlines / construction wireframes as a body whose
        lump→shell carries a ``wire`` (or the body references a wire directly) of
        coedges/edges with no bounding face — so :meth:`convert_body` yields nothing
        and the body was dropped, producing an empty scene. Returning the wires as
        ``ada.geom`` curves (Edge / IndexedPolyCurve) lets the importer wrap each in a
        Shape that glTF renders as line geometry ("no geometry left behind" — a wire has
        no surface to mesh and is not a beam, so nothing is fabricated). One entry per
        body: ``(name, [curve, ...])``.
        """
        if self._body_converters:
            return [r for c in self._body_converters for r in c.convert_all_wire_bodies()]
        results = []
        for body in self.parser.get_bodies():
            try:
                curves = [
                    c for c in (self._polyline_to_curve(pl) for pl in self._collect_body_wire_polylines(body)) if c
                ]
                if curves:
                    results.append((self._get_body_name(body), curves))
            except Exception as e:  # noqa: BLE001 - a malformed wire shouldn't abort the import
                self._report_dropped_body(body, "ACIS wire body", e)
        return results

    def _polyline_to_curve(self, pts: List[Tuple[float, float, float]]):
        """Turn an ordered point list into an ada.geom curve: a single ``Edge`` for one
        segment, else an ``IndexedPolyCurve`` of straight ``Edge`` segments."""
        if len(pts) < 2:
            return None
        segments = [geo_cu.Edge(start=Point(*pts[i]), end=Point(*pts[i + 1])) for i in range(len(pts) - 1)]
        return segments[0] if len(segments) == 1 else geo_cu.IndexedPolyCurve(segments=segments)

    def _collect_body_wire_polylines(self, body: AcisBody) -> List[List[Tuple[float, float, float]]]:
        """Gather every wire reachable from a body (body→wire and body→lump→shell→wire)."""
        wire_refs: List[int] = []
        if body.wire_ref is not None and isinstance(self.entities.get(body.wire_ref), AcisWire):
            wire_refs.append(body.wire_ref)

        lump_ref = body.lump_ref
        # Some ACIS versions parse the body's lump into the wire slot (index shift) — mirror
        # convert_body: a wire_ref that actually resolves to a Lump is the lump chain.
        if lump_ref is None and body.wire_ref is not None and isinstance(self.entities.get(body.wire_ref), AcisLump):
            lump_ref = body.wire_ref
        while lump_ref:
            lump = self.entities.get(lump_ref)
            if not isinstance(lump, AcisLump):
                break
            shell_ref = lump.shell_ref
            while shell_ref:
                shell = self.entities.get(shell_ref)
                if not isinstance(shell, AcisShell):
                    break
                w_ref = getattr(shell, "wire_ref", None)
                if w_ref is not None and isinstance(self.entities.get(w_ref), AcisWire):
                    wire_refs.append(w_ref)
                shell_ref = getattr(shell, "next_shell_ref", None)
            lump_ref = getattr(lump, "next_lump_ref", None)

        polylines = []
        for w_ref in wire_refs:
            pts = self._wire_polyline(w_ref)
            if len(pts) >= 2:
                polylines.append(pts)
        return polylines

    def _wire_polyline(self, wire_ref: int) -> List[Tuple[float, float, float]]:
        """Walk a wire's coedge chain and collect ordered, de-duplicated edge endpoints."""
        wire = self.entities.get(wire_ref)
        if not isinstance(wire, AcisWire):
            return []
        pts: List[Tuple[float, float, float]] = []
        visited = set()
        coedge_ref = wire.coedge_ref
        while coedge_ref and coedge_ref not in visited:
            visited.add(coedge_ref)
            coedge = self.entities.get(coedge_ref)
            if not isinstance(coedge, AcisCoedge):
                break
            edge = self.entities.get(coedge.edge_ref)
            if isinstance(edge, AcisEdge):
                for p in (self._vertex_point(edge.start_vertex_ref), self._vertex_point(edge.end_vertex_ref)):
                    if p is not None and (not pts or pts[-1] != p):
                        pts.append(p)
            coedge_ref = coedge.next_coedge_ref
        return pts

    def _vertex_point(self, vertex_ref: Optional[int]) -> Optional[Tuple[float, float, float]]:
        vertex = self.entities.get(vertex_ref) if vertex_ref is not None else None
        if not isinstance(vertex, AcisVertex):
            return None
        point = self.entities.get(vertex.point_ref)
        if not isinstance(point, AcisPoint):
            return None
        return (float(point.x), float(point.y), float(point.z))

    def convert_shell(self, shell: AcisShell) -> Optional[geo_su.ClosedShell | geo_su.OpenShell]:
        """
        Convert an ACIS shell to adapy ClosedShell or OpenShell.

        Args:
            shell: AcisShell entity

        Returns:
            ClosedShell or OpenShell geometry
        """
        faces = []
        visited_faces = set()

        # Collect all faces in the shell
        face_ref = shell.face_ref
        while face_ref and face_ref not in visited_faces:
            visited_faces.add(face_ref)
            face = self.entities.get(face_ref)
            if not face or not isinstance(face, AcisFace):
                break

            # Convert face
            face_geom = self.convert_face(face)
            if face_geom:
                faces.append(face_geom)

            # Move to next face
            face_ref = face.next_face_ref if hasattr(face, "next_face_ref") else None

        if not faces:
            return None

        # Assume closed shell for now (could check shell properties for open/closed)
        return geo_su.ClosedShell(cfs_faces=faces)

    def _get_face_name(self, face: AcisFace) -> str:
        """
        Get the name of a face from its attributes.

        Args:
            face: AcisFace entity

        Returns:
            Face name string
        """
        # Try to get name from attributes
        attrib_ref = face.attrib_ref
        while attrib_ref:
            attrib = self.entities.get(attrib_ref)
            if not attrib:
                break

            # Check if it's a name attribute
            if hasattr(attrib, "name") and attrib.name:
                return attrib.name

            # Try next attribute in chain
            if hasattr(attrib, "next_attrib_ref"):
                attrib_ref = attrib.next_attrib_ref
            else:
                break

        # Fallback to face index
        return f"face_{face.index}"

    def _get_body_name(self, body: AcisBody) -> str:
        """
        Get the name of a body from its attributes.

        Args:
            body: AcisBody entity

        Returns:
            Body name string
        """
        # Try to get name from attributes (similar to face naming)
        # For now, use body index
        return f"body_{body.index}"
