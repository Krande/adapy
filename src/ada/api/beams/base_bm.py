from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Literal, TypeAlias, Union

import numpy as np

import ada.api.beams.geom_beams as geo_conv
from ada.api.beams.justification import Justification, OffsetHelper
from ada.api.bounding_box import BoundingBox
from ada.api.curves import LineSegment
from ada.api.nodes import Node, get_singular_node_by_volume
from ada.api.transforms import Placement
from ada.base.physical_objects import BackendGeom
from ada.base.units import Units
from ada.core.utils import Counter
from ada.core.vector_utils import (
    is_between_endpoints,
    is_identity_rot_matrix,
    unit_vector,
    vector_length,
)
from ada.fem.concept.constraints import DofType
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.points import Point
from ada.materials import Material
from ada.materials.unit_values import density
from ada.materials.utils import get_material
from ada.sections import Section
from ada.sections.concept import SECTION_DIMENSIONS
from ada.sections.string_to_section import interpret_section_str

if TYPE_CHECKING:
    from ada import FEM, Plate
    from ada.api.beams.helpers import BeamConnectionProps
    from ada.cad import ShapeHandle
    from ada.fem.concept.base import BeamConceptFEM


section_counter = Counter(1)
material_counter = Counter(1)

# Define TypeAlias for BeamHinge types
BeamHingeConstraintType: TypeAlias = Literal["fixed", "free", "spring"]
_all_dofs = {"dx", "dy", "dz", "rx", "ry", "rz"}


@dataclass
class BeamHingeDofType:
    dof: DofType
    constraint_type: BeamHingeConstraintType
    spring_stiffness: float = 0.0

    def __post_init__(self):
        if self.dof not in _all_dofs:
            raise ValueError(
                f"Invalid dof_type: {self.constraint_type}. Must be one of 'dx', 'dy', 'dz', 'rx', 'ry', 'rz'."
            )


@dataclass
class BeamHinge:
    name: str
    dofs: list[BeamHingeDofType]

    def __hash__(self):
        return hash(self.name)

    def __eq__(self, other):
        if not isinstance(other, BeamHinge):
            return False
        return self.name == other.name

    @staticmethod
    def encastre(name: str, dof_type: BeamHingeConstraintType = "fixed") -> BeamHinge:
        """All 6 dofs are fixed"""
        dofs = []
        for dof in _all_dofs:
            dofs.append(BeamHingeDofType(dof, dof_type))
        return BeamHinge(name, dofs)

    @staticmethod
    def pinned(name: str) -> BeamHinge:
        """All 3 translational dofs are fixed, and all 3 rotational dofs are free."""
        dofs = []
        for dof in _all_dofs:
            if dof == "rx" or dof == "ry" or dof == "rz":
                dofs.append(BeamHingeDofType(dof, "free"))
            else:
                dofs.append(BeamHingeDofType(dof, "fixed"))
        return BeamHinge(name, dofs)


def _dimensions(sec: Section) -> tuple:
    """What can change in a section in place. The units stand for the outline of a section given by curves."""
    return sec.units, *(getattr(sec, name) for name in SECTION_DIMENSIONS)


class Beam(BackendGeom):
    """
    The base Beam object

    :param n1: Start position of beam. List or Node object
    :param n2: End position of beam. List or Node object
    :param sec: Section definition. Str or Section Object
    :param mat: Material. Str or Material object. String: ['S355' & 'S420'] (default is 'S355' if None is parsed)
    :param name: Name of beam
    """

    _bbox_inputs: tuple | None = None

    def __init__(
        self,
        name,
        n1: Node | Iterable,
        n2: Node | Iterable,
        sec: str | Section,
        mat: str | Material = None,
        up=None,
        angle=0.0,
        e1=None,
        e2=None,
        units=Units.M,
        hi1: BeamHinge = None,
        hi2: BeamHinge = None,
        justification: Justification | str = Justification.NA,
        **kwargs,
    ):
        from ada.api.beams.helpers import BeamConnectionProps

        super().__init__(name, units=units, **kwargs)
        self._n1 = n1 if type(n1) is Node else Node(n1[:3], units=units)
        self._n2 = n2 if type(n2) is Node else Node(n2[:3], units=units)

        self._con_props = BeamConnectionProps(self)

        self._e1 = e1 if e1 is None else Direction(*e1)
        self._e2 = e2 if e2 is None else Direction(*e2)

        self._bbox = None

        # Section and Material setup
        if isinstance(sec, str):
            sec, _ = interpret_section_str(sec, s=Units.get_scale_factor(Units.MM, self.units), units=self.units)

        self._section = sec
        self._section.refs.append(self)
        if self._section.parent is None:
            self._section.parent = self

        self._material = get_material(mat)
        self._material.refs.append(self)
        if self._material.parent is None:
            self._material.parent = self

        # Define orientations
        self._orientation = None
        self._init_orientation(angle, up)
        self._add_beam_to_node_refs()
        self._hi1 = hi1
        self._hi2 = hi2
        self._hash = None

        if isinstance(justification, str):
            justification = Justification.from_str(justification)

        self._justification = justification
        self._offset_helper = OffsetHelper(self)
        self._concept_fem: BeamConceptFEM | None = None

    @property
    def concept_fem(self) -> BeamConceptFEM:
        """FEM concepts (e.g. end supports) assigned on this beam. Created on first access."""
        if not self.has_concept_fem:
            from ada.fem.concept.base import BeamConceptFEM

            self._concept_fem = BeamConceptFEM(self)
        return self._concept_fem

    @property
    def has_concept_fem(self) -> bool:
        return getattr(self, "_concept_fem", None) is not None

    def to_fem_obj(self, *args, **kwargs) -> FEM:
        from ada.fem.concept.to_fem import add_constraint_concepts_to_fem

        fem = super().to_fem_obj(*args, **kwargs)
        if self.has_concept_fem:
            add_constraint_concepts_to_fem(self.concept_fem.constraints, fem, beams=[self])
        return fem

    @staticmethod
    def array_from_list_of_coords(
        list_of_coords: list[tuple | Point],
        sec: Section | str,
        mat: Material | str = None,
        name_gen: Iterable = None,
        make_closed=False,
    ) -> list[Beam]:
        """Create an array of beams from a list of coordinates"""
        beams = []
        ngen = name_gen if name_gen is not None else Counter(prefix="bm")
        for p1, p2 in zip(list_of_coords[:-1], list_of_coords[1:]):
            beams.append(Beam(next(ngen), p1, p2, sec, mat))

        p_start = list_of_coords[0]
        p_end = list_of_coords[-1]
        if isinstance(p_start, Point) and isinstance(p_end, Point):
            equal_end_start_point = p_start.is_equal(p_end)
        else:
            equal_end_start_point = list_of_coords[0] == list_of_coords[-1]

        if make_closed and not equal_end_start_point:
            beams.append(Beam(next(ngen), p_end, p_start, sec, mat))

        return beams

    @staticmethod
    def array_from_list_of_segments(
        segments: list[LineSegment],
        sec: Section | str,
        mat: Material | str = None,
        name_gen: Iterable = None,
        make_closed=False,
        up=None,
    ):
        beams = []
        ngen = name_gen if name_gen is not None else Counter(prefix="bm")
        for seg in segments:
            beams.append(Beam(next(ngen), seg.p1, seg.p2, sec, mat, up=up))

        if make_closed and segments[0].p1 != segments[-1].p2:
            beams.append(Beam(next(ngen), segments[-1].p2, segments[0].p1, sec, mat, up=up))

        return beams

    def _init_orientation(self, angle: float = 0.0, up: Iterable[float] | None = None) -> None:
        from ada.core.vector_transforms import compute_orientation

        # compute beam axis once
        xvec = unit_vector(self.n2.p - self.n1.p)
        key_x = tuple(xvec.tolist())
        key_up = tuple(up) if up is not None else None

        up_tup, y_tup, angle = compute_orientation(key_x, angle, key_up)

        self._orientation = Placement(self.n1.p, xvec, None, up_tup)
        self._xvec = self._orientation.xdir
        self._yvec = self._orientation.ydir
        self._up = self._orientation.zdir
        self._angle = angle

    def get_cog(self) -> Point:
        return self.offset_helper.get_cog()

    def _section_area(self) -> float:
        area = self.section.properties.Ax
        sec_units = self.section.units
        if sec_units is self._units:
            return area
        sec_scale = Units.get_scale_factor(sec_units, self._units)
        return float(area) * (sec_scale**2)

    def get_volume(self) -> float:
        area = self._section_area()
        length = self.offset_helper.get_effective_length()  # takes axial offsets into account
        return area * length

    def mass_from_volume(self, volume: float) -> float:
        """The mass (kg) of ``volume`` (in ``self.units^3``) of this beam's material."""
        return volume * density(self.material, self.units)

    def get_mass(self) -> float:
        return self.mass_from_volume(self.get_volume())

    def get_cog_and_volume(self) -> tuple[Point, float]:
        """COG and volume from a single curve-offset solve: (get_cog(), get_volume())."""
        cog, length = self.offset_helper.get_cog_and_length()
        return cog, self._section_area() * length

    def get_cog_and_mass(self) -> tuple[Point, float]:
        """COG and mass from a single curve-offset solve.

        Equivalent to (get_cog(), get_mass()) but resolves the beam's curve
        offsets / absolute placement once instead of twice — Part.calculate_cog
        needs both per beam.
        """
        cog, volume = self.get_cog_and_volume()
        return cog, self.mass_from_volume(volume)

    def is_point_on_beam(self, point: Union[np.ndarray, Node]) -> bool:
        if isinstance(point, Node):
            point = point.p

        return is_between_endpoints(point, self.n1.p, self.n2.p, incl_endpoints=True)

    def get_node_on_beam_by_point(self, point: np.ndarray) -> Node:
        """Returns node on beam from point"""
        if not is_between_endpoints(point, self.n1.p, self.n2.p):
            raise ValueError(f"The node is not on line and between the beam end points, p: {point}, bm: {self}")

        return get_singular_node_by_volume(self.parent.fem.nodes, point)

    def get_node_on_beam_by_fraction(self, fraction: float) -> Node:
        """Returns node as a fraction of the beam length from n1-node."""

        if not 0.0 < fraction < 1.0:
            raise ValueError(f"Fraction {fraction} is not between 0 and 1")

        return get_singular_node_by_volume(self.parent.fem.nodes, self.n1.p + fraction * self.length * self.xvec)

    def get_outer_points_at_point(self, point: Point, section: Section | None = None) -> list[Point]:
        """The outline of ``section``, by default the beam's own, with its origin at ``point``"""
        from itertools import chain

        from ada.core.vector_transforms import local_2_global_points

        section_profile = (section or self.section).get_section_profile(False)
        if section_profile.disconnected:
            ot = list(chain.from_iterable([x.points2d for x in section_profile.outer_curve_disconnected]))
        else:
            ot = section_profile.outer_curve.points2d

        yv = self.yvec
        xv = self.xvec

        return local_2_global_points(ot, point, yv, xv)

    def get_outer_points(self) -> tuple[list[Point], list[Point]]:
        """Returns outer points of beam, where its solid is"""
        if self.section.type == self.section.TYPES.CHANNEL:
            from ada.core.vector_transforms import local_2_global_points

            frame = geo_conv.straight_beam_frame(self)
            outline = self.section.get_section_profile(True).outer_curve.points2d
            p1, p2 = (local_2_global_points(outline, p, frame.yvec, frame.xvec) for p in (frame.origin, frame.end))
            return p1, p2
        # An eccentricity runs from the section's origin to the node (``OffsetHelper.curve_offset_local``)
        p1 = self.n1.p - self.e1 if self.e1 is not None else self.n1.p
        p2 = self.n2.p - self.e2 if self.e2 is not None else self.n2.p
        end_section = getattr(self, "taper", None) or self.section
        if not self.offset_helper.has_offset_intent():
            # The outline is drawn from the profile ORIGIN; a beam that states no offset has on its node line what
            # ``Config().geom_beam_no_offset_reference`` says, by default its centroid, one centroid shift off the
            # origin for an angle or a T (as the solid, ``straight_beam_frame``, draws it).
            from ada.api.beams.justification import no_offset_node_line_local

            dz1, dz2 = (float(no_offset_node_line_local(s, strict=False)[2]) for s in (self.section, end_section))
            if dz1 != 0.0 or dz2 != 0.0:
                up = np.asarray(self.up, dtype=float)
                p1 = Point(*(np.asarray(p1, dtype=float) - dz1 * up))
                p2 = Point(*(np.asarray(p2, dtype=float) - dz2 * up))
        nodes_p1 = self.get_outer_points_at_point(p1)
        nodes_p2 = self.get_outer_points_at_point(p2, end_section)

        return nodes_p1, nodes_p2

    def copy_to(
        self, name: str = None, p1=None, p2=None, rotation_axis: Iterable[float] = None, rotation_angle: float = None
    ) -> Beam:
        """Copy beam to new position"""
        if p1 is None and p2 is None:
            p1 = self.n1.p.copy()
            p2 = self.n2.p.copy()

        elif p2 is None and p1 is not None:
            p2 = p1 + self.length * self.xvec
        elif p1 is None and p2 is not None:
            p1 = p2 - self.length * self.xvec

        if name is None:
            name = self.name

        bm = Beam(name, p1, p2, sec=self.section.copy_to(), mat=self.material.copy_to())

        if rotation_axis is not None:
            if rotation_angle is None:
                raise ValueError("To apply rotation you also need to specify a rotation angle")

            bm.placement = bm.placement.rotate(rotation_axis, rotation_angle)
        else:
            if rotation_angle is not None:
                raise ValueError("To apply rotation you also need to specify a rotation axis")

        return bm

    def bbox(self) -> BoundingBox:
        """Bounding Box of beam"""
        inputs = self._axis_and_section()
        if self._bbox is None or self._bbox_inputs != inputs:
            self._bbox = BoundingBox(self)
            self._bbox_inputs = inputs

        return self._bbox

    def _axis_and_section(self) -> tuple:
        """The node positions and section dimensions. Nodes and sections are shared between beams, and change
        without a setter of the beam being called."""
        return tuple(self.n1.p.tolist()), tuple(self.n2.p.tolist()), _dimensions(self.section)

    def _shared_inputs(self) -> tuple:
        return self._axis_and_section() + super()._shared_inputs()

    def line_occ(self):
        from ada.cad import active_backend

        return active_backend().make_wire([self.n1.p, self.n2.p])

    def shell_occ(self) -> ShapeHandle:
        from ada.cad.shape_cache import get_shell_occ

        return get_shell_occ(self)

    def solid_occ(self) -> ShapeHandle:
        from ada.cad.shape_cache import get_solid_occ

        return get_solid_occ(self)

    def solid_geom(self) -> Geometry:
        return geo_conv.straight_beam_to_geom(self)

    def shell_geom(self) -> Geometry:
        geom = geo_conv.straight_beam_to_geom(self, is_solid=False)
        return geom

    def get_cut_surfaces(self, deflection: float = 1e-3, tol: float = 1e-4):
        from ada.api.beams.cut_surfaces import extract_cut_surfaces

        return extract_cut_surfaces(self, deflection=deflection, tol=tol)

    def _add_beam_to_node_refs(self) -> None:
        """Add beam to refs on nodes"""
        for beam_node in self.nodes:
            beam_node.add_obj_to_refs(self)

    def _remove_beam_from_node_refs(self) -> None:
        """Remove beam from refs on nodes"""
        for beam_node in self.nodes:
            beam_node.remove_obj_from_refs(self)

    def to_plates(self) -> list[Plate]:
        """Create a plate representation of the beam."""
        from ada import Counter, Plate

        sec = self.section
        if sec.type != sec.TYPES.BOX:
            raise ValueError("Only box sections can be converted to plates for now")

        pl_ng = Counter(prefix=f"bm_{self.name}_pl")
        plates = []
        start_p, end_p = self.get_outer_points()
        start_p = [*start_p, start_p[0]]
        end_p = [*end_p, end_p[0]]

        thick = [sec.t_ftop, sec.t_w, sec.t_fbtn, sec.t_w]
        for i, ((p1, p2), (p3, p4)) in enumerate(zip(zip(start_p[:-1], start_p[1:]), zip(end_p[:-1], end_p[1:]))):
            pl = Plate.from_3d_points(next(pl_ng), (p1, p2, p4, p3), thick[i], self.material, flip_normal=True)
            plates.append(pl)

        return plates

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if self._units == value:
            return

        self.n1.units = value
        self.n2.units = value
        self.section.units = value
        self.material.units = value
        for pen in self.booleans:
            pen.units = value
        scale = Units.get_scale_factor(self._units, value)
        self._e1, self._e2 = (None if e is None else Direction(*(e * scale)) for e in (self._e1, self._e2))
        self._placement = self._placement.with_scaled_origin(scale)
        self._orientation = self._orientation.with_scaled_origin(scale)

        self._units = value
        self._geometry_changed()
        # Todo: incorporate change_type
        # self.change_type = ChangeAction.MODIFIED

    @property
    def section(self) -> Section:
        return self._section

    @section.setter
    def section(self, value: Section):
        old = self._section
        if value is old:
            return
        self._section = value
        self._section.refs.append(self)
        old.refs.remove(self)
        self._geometry_changed()

    @property
    def material(self) -> Material:
        return self._material

    @material.setter
    def material(self, value: Material):
        """Keeps ``Material.refs`` in step, as the constructor does: ``consolidate_materials`` and
        ``merge_materials_by_properties`` find a material's users through its refs, so a beam given a material here
        and missing from its refs kept pointing at a duplicate the IFC writer then refused ("is not among synced
        materials")."""
        old = self._material
        if value is old:
            return
        self._material = value
        if old is not None:
            old.unlink_ref(self)
        if value is not None:
            value.link_ref(self)

    @property
    def orientation(self) -> Placement:
        """This is the local orientation and position of the Beam within the local placement object"""
        return self._orientation

    @orientation.setter
    def orientation(self, value: Placement):
        self._orientation = value
        self._geometry_changed()

    @property
    def member_type(self):
        """``Column`` | ``Girder`` | ``Brace``, by the axis in the beam's own frame. In a part that is turned, ask
        ``ada.api.member_frames.MemberFrames.member_type`` for how the beam stands in the world."""
        from ada.api.beams.helpers import member_type_of_axis

        return member_type_of_axis(self.xvec)

    @property
    def connection_props(self) -> BeamConnectionProps:
        return self._con_props

    @property
    def length(self) -> float:
        """Returns the length of the beam"""
        p1 = self.n1.p.copy()
        p2 = self.n2.p.copy()

        if self.e1 is not None:
            p1 += self.e1
        if self.e2 is not None:
            p2 += self.e2
        return vector_length(p2 - p1)

    @property
    def ori(self):
        """Get the x-vector, y-vector and z-vector of a given beam"""

        return self.xvec, self.yvec, self.up

    @property
    def xvec(self) -> Direction:
        """Local X-vector"""
        return self._xvec

    @property
    def yvec(self) -> Direction:
        """Local Y-vector"""
        return self._yvec

    @property
    def up(self) -> Direction:
        return self._up

    @up.setter
    def up(self, value: Direction):
        self._init_orientation(up=value)
        self._geometry_changed()

    @property
    def xvec_e(self) -> Direction:
        """Local X-vector (including eccentricities)"""
        if self.e1 is not None:
            p1 = np.array([float(x) + float(self.e1[i]) for i, x in enumerate(self.n1.p.copy())])
        else:
            p1 = self.n1.p.copy()
        if self.e2 is not None:
            p2 = np.array([float(x) + float(self.e2[i]) for i, x in enumerate(self.n2.p.copy())])
        else:
            p2 = self.n2.p.copy()
        return Direction(*unit_vector(p2 - p1))

    @property
    def n1(self) -> Node:
        return self._n1

    def axis_global(self) -> tuple[np.ndarray, np.ndarray]:
        """This beam's (start, end) in global coordinates.

        The nodes are expressed in the beam's own frame, so a beam inside a
        placed :class:`~ada.Part` has to be pushed through the accumulated
        placement. Exporters share this so they cannot disagree on where a beam
        is — the Genie SAT body imprints the axis onto the plates and the XML
        references the resulting edge, and the two must land on each other.
        """
        from ada.api.transforms import Placement

        p1, p2 = np.asarray(self._n1.p, dtype=float), np.asarray(self._n2.p, dtype=float)
        if self.placement.is_identity():
            return p1, p2

        ident = Placement()
        abs_place = self.placement.get_absolute_placement(include_rotations=True)
        if not is_identity_rot_matrix(abs_place.rot_matrix):
            moved = abs_place.transform_array_from_other_place(np.asarray([p1, p2]), ident)
            return moved[0], moved[1]
        return abs_place.origin + p1, abs_place.origin + p2

    @n1.setter
    def n1(self, new_node: Node):
        self._n1.remove_obj_from_refs(self)
        self._n1 = new_node  # .get_main_node_at_point()
        self._n1.add_obj_to_refs(self)
        self._geometry_changed()

    @property
    def n2(self) -> Node:
        return self._n2

    @n2.setter
    def n2(self, new_node: Node):
        self._n2.remove_obj_from_refs(self)
        self._n2 = new_node  # .get_main_node_at_point()
        self._n2.add_obj_to_refs(self)
        self._geometry_changed()

    @property
    def e1(self) -> Direction:
        return self._e1

    @e1.setter
    def e1(self, value: Iterable):
        self._e1 = Direction(*value)
        self._geometry_changed()

    @property
    def e2(self) -> Direction:
        return self._e2

    @e2.setter
    def e2(self, value: Iterable):
        self._e2 = Direction(*value)
        self._geometry_changed()

    @property
    def justification(self) -> Justification:
        return self._justification

    @justification.setter
    def justification(self, value: Justification | str):
        if isinstance(value, str):
            value = Justification.from_str(value)
        self._justification = value
        self._geometry_changed()

    @property
    def offset_helper(self) -> OffsetHelper:
        return self._offset_helper

    @property
    def nodes(self) -> list[Node]:
        return [self.n1, self.n2]

    @property
    def angle(self) -> float:
        return self._angle

    @angle.setter
    def angle(self, value: float):
        self._init_orientation(value)
        self._geometry_changed()

    @property
    def hinge1(self) -> BeamHinge:
        return self._hi1

    @hinge1.setter
    def hinge1(self, value: BeamHinge):
        self._hi1 = value

    @property
    def hinge2(self) -> BeamHinge:
        return self._hi2

    @hinge2.setter
    def hinge2(self, value: BeamHinge):
        self._hi2 = value

    def __hash__(self):
        if self._hash is None:
            self._hash = hash(self.guid)
        return self._hash

    def __eq__(self, other: Beam):
        if not isinstance(other, Beam):
            return False
        return self.guid == other.guid

    def __setstate__(self, state):
        self.__dict__ = state

    def __getstate__(self):
        return self.__dict__

    def __repr__(self):
        p1s = self.n1.p.tolist()
        p2s = self.n2.p.tolist()
        secn = self.section.sec_str
        matn = self.material.name
        return f'{self.__class__.__name__}("{self.name}", {p1s}, {p2s}, "{secn}", "{matn}")'
