"""Streaming AP242 / AP214 STEP (ISO-10303-21) writer.

Kernel-free: this module imports no CAD kernel (no OpenCASCADE, no adacpp). It
authors the STEP B-rep entities directly from adapy's parametric geometry
(``ExtrudedAreaSolid``) and streams them one object at a time, so peak memory is
O(number of objects) rather than O(total geometry).

This exists because the OCC ``STEPCAFControl_Writer`` path accumulates every
solid into a ``TopoDS_Compound`` + an XCAF document and then builds a second
full in-memory copy (the AP242 entity graph) during ``Transfer`` before writing
-- the peak holds both at once and OOM-kills the viewer worker on large FEM
models. See ``Part.to_stp(..., writer="stream")``.

Geometry coverage:

* plain extrusions (plates, straight beams, straight pipe segments): ``PLANE`` faces,
  and true ``CYLINDRICAL_SURFACE`` faces for arcs and circles. Hollow sections become
  inner bounds on the end caps;
* revolves, swept disks, fixed-reference sweeps and tapered extrusions: the exact
  surfaces, or B-splines within a stated tolerance along a path that is neither lines
  nor arcs (``ada.geom.sweep_brep``);
* CSG primitives and shapes that are a B-rep already;
* a solid with boolean operations when a CAD backend is there to evaluate them.

What has none of these forms is skipped, and counted with the reason in the returned
stats; a solid that could only be written as facets is counted there too.
"""

from __future__ import annotations

import io
import logging
import math
import pathlib
from dataclasses import dataclass, field, replace

from ada.cad.step_members import step_string

logger = logging.getLogger(__name__)


def _name_text(name) -> str:
    """``name`` as it goes between the quotes of a STEP string."""
    return step_string(str(name))[1:-1]


# --------------------------------------------------------------------------- #
# Geometry IR
# --------------------------------------------------------------------------- #
@dataclass
class Seg:
    """One boundary segment in 2D profile coordinates."""

    kind: str  # "line" | "arc" | "spline"
    start: tuple
    end: tuple
    mid: tuple | None = None  # on-curve midpoint, required for kind == "arc"
    spline: object | None = None  # a 2D-profile BSplineCurveWithKnots, required for kind == "spline"


@dataclass
class Extrusion:
    origin: tuple  # profile-plane origin in world coords
    xdir: tuple  # profile local +x in world coords (unit)
    normal: tuple  # extrude axis = profile +z in world coords (unit)
    depth: float  # extrude distance along +normal
    outer: list  # list[Seg], closed, CCW about +normal
    inners: list = field(default_factory=list)  # list[list[Seg]], closed, CW about +normal
    name: str = "obj"
    color: tuple | None = None  # rgb in 0..1, or None


# --------------------------------------------------------------------------- #
# Tiny vector helpers (plain tuples, no numpy)
# --------------------------------------------------------------------------- #
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    if n == 0.0:
        raise ValueError("cannot normalize a zero-length vector")
    return (a[0] / n, a[1] / n, a[2] / n)


def _mirrors(m) -> bool:
    """Whether the row-major flat 4x4 ``m`` (None for the identity) turns a right-handed frame into a left-handed one."""
    return m is not None and _dot(m[0:3], _cross(m[4:7], m[8:11])) < 0.0


def _unit_or(a, default=(0.0, 0.0, 1.0)):
    """Like :func:`_unit` but returns ``default`` for a zero-length vector instead
    of raising — used in the B-rep emitters where a degenerate (zero-length) edge in
    real CAD data must not sink the whole solid."""
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n else default


# --------------------------------------------------------------------------- #
# 2D arc helpers (profile plane)
# --------------------------------------------------------------------------- #
def _arc_center_2d(a, m, b):
    """Circumcenter of the three 2D points a, m, b."""
    ax, ay = a
    mx, my = m
    bx, by = b
    d = 2.0 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-18:
        raise ValueError("degenerate arc: start/mid/end are collinear")
    a2 = ax * ax + ay * ay
    m2 = mx * mx + my * my
    b2 = bx * bx + by * by
    ux = (a2 * (my - by) + m2 * (by - ay) + b2 * (ay - my)) / d
    uy = (a2 * (bx - mx) + m2 * (ax - bx) + b2 * (mx - ax)) / d
    return (ux, uy)


def _arc_is_ccw(a, m, b, center):
    """True if travelling a -> m -> b sweeps CCW about +z (in profile 2D)."""
    cx, cy = center
    ang_a = math.atan2(a[1] - cy, a[0] - cx)
    ang_m = math.atan2(m[1] - cy, m[0] - cx)
    ang_b = math.atan2(b[1] - cy, b[0] - cx)
    two_pi = 2.0 * math.pi
    dm = (ang_m - ang_a) % two_pi
    db = (ang_b - ang_a) % two_pi
    return 0.0 < dm < db


# --------------------------------------------------------------------------- #
# Schema presets
# --------------------------------------------------------------------------- #
_SCHEMAS = {
    "AP242": {
        "file_schema": "AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }",
        "app_context": "managed model based 3d engineering",
        "protocol": "ap242_managed_model_based_3d_engineering_mim_lf",
        "year": 2014,
    },
    "AP214": {
        "file_schema": "AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }",
        "app_context": "core data for automotive mechanical design processes",
        "protocol": "automotive_design",
        "year": 2010,
    },
}


# --------------------------------------------------------------------------- #
# Streaming writer
# --------------------------------------------------------------------------- #
class Ap242StreamWriter:
    """Stream extrusions to an open text file handle as STEP Part-21."""

    def __init__(
        self,
        fh,
        *,
        schema="AP242",
        length_unit="METRE",
        length_prefix=None,
        product_name="model",
        uncertainty=1e-6,
        timestamp="1970-01-01T00:00:00",
        context_style="standard",
        assembly=True,
    ):
        schema = schema.upper()
        if schema not in _SCHEMAS:
            raise ValueError(f"unknown schema {schema!r}; expected one of {list(_SCHEMAS)}")
        if context_style not in ("standard", "simple"):
            raise ValueError("context_style must be 'standard' or 'simple'")
        self.fh = fh
        self.schema = schema
        self.length_unit = length_unit
        self.length_prefix = length_prefix  # None or e.g. "MILLI"
        self.product_name = product_name
        self.uncertainty = uncertainty
        self.timestamp = timestamp
        self.context_style = context_style
        # assembly=True emits one named component PRODUCT per member under a root
        # assembly PRODUCT (flat NEXT_ASSEMBLY_USAGE_OCCURRENCE tree), so member
        # names show up in CAD assembly trees -- parity with the OCC XCAF writer.
        # assembly=False emits all solids into one anonymous representation.
        self.assembly = assembly
        self._id = 0
        self._tf = None  # the flat 4x4 the geometry written now is placed by; None for ``_t`` alone
        self._t = (0.0, 0.0, 0.0)
        self._geom_ctx = None
        self._ident_axis = None  # shared identity AXIS2_PLACEMENT_3D (lazy)
        self._solids = []  # used when assembly is False
        self._styled = []
        # One entry per assembly OCCURRENCE: (component_pd, component_sr, name,
        # parent_rep_id, transform). transform is a flat-16 4x4 world placement
        # ridden by the leaf NAUO (None = identity, e.g. baked add_brep). The same
        # (pd, sr) repeats across a shared solid's instances — true STEP instancing.
        self._instances = []
        # Nested assembly tree rebuilt from per-solid instance paths: intermediate
        # nodes shared by their representation id (rep_id), so a sub-assembly placed
        # N times is ONE PRODUCT with N usage edges. Bounded by the assembly count.
        self._asm_nodes: dict = {}  # rep_id -> node name
        self._asm_parent: dict = {}  # rep_id -> parent rep_id (or None = under root)
        self._began = False
        self._ended = False
        #: Solids written as triangles because no exact or smooth form of them was found.
        self.faceted_solids = 0
        #: How many of the objects written are surface models, in which no reader finds a solid.
        self.surface_models = 0
        #: Why the last geometry had no exact or smooth form, when there is more to say than its type.
        self.refusal: str | None = None
        #: Take the direction of a closed edge (a full circle) from its ORIENTED_EDGE flag: its ends do not tell.
        self.closed_edge_flags = False

    # -- low level ---------------------------------------------------------- #
    def _w(self, body):
        self._id += 1
        self.fh.write(f"#{self._id}={body};\n")
        return self._id

    @staticmethod
    def _r(x):
        """Format a float as a STEP real (always carries a decimal point)."""
        s = "%.12g" % float(x)
        if "e" in s or "E" in s:
            mant, _, exp = s.replace("E", "e").partition("e")
            if "." not in mant:
                mant += "."
            return mant + "E" + exp
        if "." not in s:
            s += "."
        return s

    def _p3(self, p):
        return f"({self._r(p[0])},{self._r(p[1])},{self._r(p[2])})"

    @staticmethod
    def _refs(ids):
        return "(" + ",".join(f"#{i}" for i in ids) + ")"

    # -- geometry primitives ------------------------------------------------ #
    def _pt(self, p):
        return self._w(f"CARTESIAN_POINT('',{self._p3(p)})")

    def _dir(self, v):
        return self._w(f"DIRECTION('',{self._p3(self._td(v))})")

    def _vertex(self, pt_id):
        return self._w(f"VERTEX_POINT('',#{pt_id})")

    def _line_edge(self, v0, p0, v1, p1):
        # The ends are placed already, and so is the direction between them: ``_dir`` would turn it once more.
        d = _unit_or(_sub(p1, p0))
        dir_id = self._w(f"DIRECTION('',{self._p3(d)})")
        vec_id = self._w(f"VECTOR('',#{dir_id},1.)")
        p0_id = self._pt(p0)
        line_id = self._w(f"LINE('',#{p0_id},#{vec_id})")
        return self._w(f"EDGE_CURVE('',#{v0},#{v1},#{line_id},.T.)")

    def _arc_edge(self, v0, p0, v1, p1, center3, ref3, radius, same_sense, axis3):
        loc_id = self._pt(center3)
        axis_id = self._dir(axis3)
        ref_id = self._dir(ref3)
        a2p = self._w(f"AXIS2_PLACEMENT_3D('',#{loc_id},#{axis_id},#{ref_id})")
        circ_id = self._w(f"CIRCLE('',#{a2p},{self._r(radius)})")
        flag = ".T." if same_sense else ".F."
        return self._w(f"EDGE_CURVE('',#{v0},#{v1},#{circ_id},{flag})")

    def _oriented(self, edge_id, sense):
        flag = ".T." if sense else ".F."
        return self._w(f"ORIENTED_EDGE('',*,*,#{edge_id},{flag})")

    def _edge_loop(self, oriented_ids):
        return self._w(f"EDGE_LOOP('',{self._refs(oriented_ids)})")

    def _plane(self, loc, axis, ref):
        loc_id = self._pt(loc)
        axis_id = self._dir(axis)
        ref_id = self._dir(ref)
        a2p = self._w(f"AXIS2_PLACEMENT_3D('',#{loc_id},#{axis_id},#{ref_id})")
        return self._w(f"PLANE('',#{a2p})")

    def _cylinder(self, center, axis, ref, radius):
        loc_id = self._pt(center)
        axis_id = self._dir(axis)
        ref_id = self._dir(ref)
        a2p = self._w(f"AXIS2_PLACEMENT_3D('',#{loc_id},#{axis_id},#{ref_id})")
        return self._w(f"CYLINDRICAL_SURFACE('',#{a2p},{self._r(radius)})")

    def _axis2(self, center, axis, ref):
        return self._w(f"AXIS2_PLACEMENT_3D('',#{self._pt(center)},#{self._dir(axis)},#{self._dir(ref)})")

    def _conical(self, center, axis, ref, radius, semi_angle):
        a2p = self._axis2(center, axis, ref)
        return self._w(f"CONICAL_SURFACE('',#{a2p},{self._r(radius)},{self._r(semi_angle)})")

    def _spherical(self, center, axis, ref, radius):
        a2p = self._axis2(center, axis, ref)
        return self._w(f"SPHERICAL_SURFACE('',#{a2p},{self._r(radius)})")

    def _toroidal(self, center, axis, ref, major_radius, minor_radius):
        a2p = self._axis2(center, axis, ref)
        return self._w(f"TOROIDAL_SURFACE('',#{a2p},{self._r(major_radius)},{self._r(minor_radius)})")

    def _ellipse_edge(self, v0, v1, center3, ref3, axis3, semi1, semi2, same_sense):
        a2p = self._axis2(center3, axis3, ref3)
        ell = self._w(f"ELLIPSE('',#{a2p},{self._r(semi1)},{self._r(semi2)})")
        flag = ".T." if same_sense else ".F."
        return self._w(f"EDGE_CURVE('',#{v0},#{v1},#{ell},{flag})")

    # -- free-form (B-spline) geometry -------------------------------------- #
    def _ilist(self, values):
        return "(" + ",".join(str(int(v)) for v in values) + ")"

    def _rlist(self, values):
        return "(" + ",".join(self._r(v) for v in values) + ")"

    def _bspline_surface(self, s):
        """Emit a B_SPLINE_SURFACE_WITH_KNOTS (or the rational complex-instance form
        when weights are present) and return its id. Control-point grid is u rows ×
        v cols, row-major; points are translated by the active instance offset, same
        as vertices, so the surface stays coincident with its trimming edges."""
        rows = list(s.control_points_list)  # list[list[Point]] (u × v)
        grid = "(" + ",".join("(" + ",".join(f"#{self._pt(self._tp(p))}" for p in row) + ")" for row in rows) + ")"
        form = s.surface_form.value
        uc = ".T." if s.u_closed else ".F."
        vc = ".T." if s.v_closed else ".F."
        si = ".T." if s.self_intersect else ".F."
        spec = s.knot_spec.value
        umul, vmul = self._ilist(s.u_multiplicities), self._ilist(s.v_multiplicities)
        uk, vk = self._rlist(s.u_knots), self._rlist(s.v_knots)
        weights = getattr(s, "weights_data", None)
        if weights:
            wgrid = "(" + ",".join(self._rlist(row) for row in weights) + ")"
            # AIM rational form: a named complex instance combining the B-spline
            # supertypes (sub-records carry no '' name; alphabetical type order).
            body = (
                f"BOUNDED_SURFACE()B_SPLINE_SURFACE({s.u_degree},{s.v_degree},{grid},.{form}.,{uc},{vc},{si})"
                f"B_SPLINE_SURFACE_WITH_KNOTS({umul},{vmul},{uk},{vk},.{spec}.)"
                f"GEOMETRIC_REPRESENTATION_ITEM()RATIONAL_B_SPLINE_SURFACE({wgrid})REPRESENTATION_ITEM('')SURFACE()"
            )
            self._id += 1
            self.fh.write(f"#{self._id}=({body});\n")
            return self._id
        return self._w(
            f"B_SPLINE_SURFACE_WITH_KNOTS('',{s.u_degree},{s.v_degree},{grid},"
            f".{form}.,{uc},{vc},{si},{umul},{vmul},{uk},{vk},.{spec}.)"
        )

    def _bspline_curve(self, c):
        """Emit a B_SPLINE_CURVE_WITH_KNOTS (or the rational complex-instance form)
        and return its id. Used as the basis curve of a curved EDGE_CURVE."""
        cps = "(" + ",".join(f"#{self._pt(self._tp(p))}" for p in c.control_points_list) + ")"
        form = c.curve_form.value
        closed = ".T." if c.closed_curve else ".F."
        si = ".T." if c.self_intersect else ".F."
        spec = c.knot_spec.value
        mult, kn = self._ilist(c.knot_multiplicities), self._rlist(c.knots)
        weights = getattr(c, "weights_data", None)
        if weights:
            body = (
                f"BOUNDED_CURVE()B_SPLINE_CURVE({c.degree},{cps},.{form}.,{closed},{si})"
                f"B_SPLINE_CURVE_WITH_KNOTS({mult},{kn},.{spec}.)CURVE()GEOMETRIC_REPRESENTATION_ITEM()"
                f"RATIONAL_B_SPLINE_CURVE({self._rlist(weights)})REPRESENTATION_ITEM('')"
            )
            self._id += 1
            self.fh.write(f"#{self._id}=({body});\n")
            return self._id
        return self._w(f"B_SPLINE_CURVE_WITH_KNOTS('',{c.degree},{cps},.{form}.,{closed},{si},{mult},{kn},.{spec}.)")

    def _bspline_basis_from_cps(self, cps3d, spline):
        """B_SPLINE_CURVE_WITH_KNOTS from ALREADY-LIFTED world 3D control points (unlike ``_bspline_curve``
        which lifts 2D profile points via the active-instance offset). The basis for a swept boundary
        edge and its SURFACE_OF_LINEAR_EXTRUSION side surface."""
        cps = "(" + ",".join(f"#{self._pt(p)}" for p in cps3d) + ")"
        form = spline.curve_form.value
        closed = ".T." if spline.closed_curve else ".F."
        si = ".T." if spline.self_intersect else ".F."
        spec = spline.knot_spec.value
        mult, kn = self._ilist(spline.knot_multiplicities), self._rlist(spline.knots)
        weights = getattr(spline, "weights_data", None)
        if weights:
            body = (
                f"BOUNDED_CURVE()B_SPLINE_CURVE({spline.degree},{cps},.{form}.,{closed},{si})"
                f"B_SPLINE_CURVE_WITH_KNOTS({mult},{kn},.{spec}.)CURVE()GEOMETRIC_REPRESENTATION_ITEM()"
                f"RATIONAL_B_SPLINE_CURVE({self._rlist(weights)})REPRESENTATION_ITEM('')"
            )
            self._id += 1
            self.fh.write(f"#{self._id}=({body});\n")
            return self._id
        return self._w(
            f"B_SPLINE_CURVE_WITH_KNOTS('',{spline.degree},{cps},.{form}.,{closed},{si},{mult},{kn},.{spec}.)"
        )

    def _bspline_edge(self, v0, v1, cps3d, spline):
        """EDGE_CURVE on a B-spline basis (same_sense .T. — the segment is oriented start->end, and the
        spline was reversed by _reverse when the loop winding demanded it)."""
        basis = self._bspline_basis_from_cps(cps3d, spline)
        return self._w(f"EDGE_CURVE('',#{v0},#{v1},#{basis},.T.)")

    def _axis1(self, loc, axis):
        return self._w(f"AXIS1_PLACEMENT('',#{self._pt(loc)},#{self._dir(axis)})")

    def _geom_curve(self, g):
        """Emit a standalone geometric CURVE (the swept profile of a swept surface)
        and return its id, or None for an unsupported curve type."""
        import ada.geom.curves as cu

        if isinstance(g, cu.Line):
            vec = self._w(f"VECTOR('',#{self._dir(g.dir)},1.)")
            return self._w(f"LINE('',#{self._pt(self._tp(g.pnt))},#{vec})")
        if isinstance(g, cu.Circle):
            pos = g.position
            a2p = self._axis2(self._tp(pos.location), self._turn_axis(pos), _axis_or(pos.ref_direction, (1, 0, 0)))
            return self._w(f"CIRCLE('',#{a2p},{self._r(g.radius)})")
        if isinstance(g, cu.Ellipse):
            pos = g.position
            a2p = self._axis2(self._tp(pos.location), self._turn_axis(pos), _axis_or(pos.ref_direction, (1, 0, 0)))
            return self._w(f"ELLIPSE('',#{a2p},{self._r(g.semi_axis1)},{self._r(g.semi_axis2)})")
        if isinstance(g, cu.BSplineCurveWithKnots):
            return self._bspline_curve(g)
        return None

    # -- lifecycle ---------------------------------------------------------- #
    def __enter__(self):
        self.begin()
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.end()
        return False

    def begin(self):
        if self._began:
            raise RuntimeError("begin() called twice")
        self._began = True
        sch = _SCHEMAS[self.schema]
        fh = self.fh
        fh.write("ISO-10303-21;\n")
        fh.write("HEADER;\n")
        fh.write("FILE_DESCRIPTION(('streaming FEM plate/beam export'),'2;1');\n")
        fh.write(
            "FILE_NAME('%s','%s',(''),(''),'ap242_stream','adapy','');\n"
            % (_name_text(self.product_name), self.timestamp)
        )
        fh.write("FILE_SCHEMA(('%s'));\n" % sch["file_schema"])
        fh.write("ENDSEC;\n")
        fh.write("DATA;\n")

        app = self._w(f"APPLICATION_CONTEXT('{sch['app_context']}')")
        self._w(f"APPLICATION_PROTOCOL_DEFINITION('international standard','{sch['protocol']}',{sch['year']},#{app})")
        self._prod_ctx = self._w(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
        self._pd_ctx = self._w(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')")

        if self.context_style == "simple":
            self._geom_ctx = self._w("GEOMETRIC_REPRESENTATION_CONTEXT('','3D',3)")
            return

        prefix = "." + self.length_prefix + "." if self.length_prefix else "$"
        len_unit = self._w(f"(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT({prefix},.{self.length_unit}.))")
        ang_unit = self._w("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
        sol_unit = self._w("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
        unc = self._w(
            f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE({self._r(self.uncertainty)}),"
            f"#{len_unit},'distance_accuracy_value','edge curve and vertex accuracy')"
        )
        self._geom_ctx = self._w(
            "(GEOMETRIC_REPRESENTATION_CONTEXT(3)"
            f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc}))"
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{len_unit},#{ang_unit},#{sol_unit}))"
            "REPRESENTATION_CONTEXT('Context','3D'))"
        )

    def end(self):
        if not self._began:
            raise RuntimeError("end() called before begin()")
        if self._ended:
            return
        self._ended = True

        if self.assembly:
            self._emit_assembly_root()
        else:
            self._emit_single_rep()

        if self._styled:
            self._w(
                "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',"
                f"{self._refs(self._styled)},#{self._geom_ctx})"
            )

        self.fh.write("ENDSEC;\n")
        self.fh.write("END-ISO-10303-21;\n")

    def _emit_single_rep(self):
        """All solids in one anonymous representation (assembly=False)."""
        name = _name_text(self.product_name)
        axis = self._identity_axis()
        items = [axis, *self._solids]
        rep = self._w(f"ADVANCED_BREP_SHAPE_REPRESENTATION('{name}',{self._refs(items)},#{self._geom_ctx})")
        product = self._w(f"PRODUCT('{name}','{name}','',(#{self._prod_ctx}))")
        self._w(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{product}))")
        pdf = self._w(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        pd = self._w(f"PRODUCT_DEFINITION('design','',#{pdf},#{self._pd_ctx})")
        pds = self._w(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")
        self._w(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{rep})")

    def _emit_assembly_prod(self, name, geom_items):
        """One assembly/organisational PRODUCT + its (shape) representation. Returns
        ``(product_definition_id, shape_representation_id)``."""
        sr = self._w(f"SHAPE_REPRESENTATION('{name}',({self._refs(geom_items)}),#{self._geom_ctx})")
        product = self._w(f"PRODUCT('{name}','{name}','',(#{self._prod_ctx}))")
        self._w(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{product}))")
        pdf = self._w(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        pd = self._w(f"PRODUCT_DEFINITION('design','',#{pdf},#{self._pd_ctx})")
        pds = self._w(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")
        self._w(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{sr})")
        return pd, sr

    def _axis_from_matrix(self, m):
        """AXIS2_PLACEMENT_3D from a flat row-major 4x4: location = translation
        column, axis = local +z (3rd column), ref_direction = local +x (1st)."""
        loc = (m[3], m[7], m[11])
        z = (m[2], m[6], m[10])
        x = (m[0], m[4], m[8])
        return self._w(f"AXIS2_PLACEMENT_3D('',#{self._pt(loc)},#{self._dir(z)},#{self._dir(x)})")

    def _emit_nauo(self, idx, name, parent_pd, parent_sr, child_pd, child_sr, tf=None):
        """Link child product under parent via NEXT_ASSEMBLY_USAGE_OCCURRENCE, with
        the occurrence's relative placement (``tf`` flat-16, or identity when None)
        carried by the CONTEXT_DEPENDENT_SHAPE_REPRESENTATION transform."""
        axis = self._identity_axis()
        target = axis if tf is None else self._axis_from_matrix(tf)
        nauo = self._w(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('{idx}','{name}','',#{parent_pd},#{child_pd},$)")
        nauo_pds = self._w(f"PRODUCT_DEFINITION_SHAPE('','',#{nauo})")
        idt = self._w(f"ITEM_DEFINED_TRANSFORMATION('','',#{axis},#{target})")
        rrwt = self._w(
            f"(REPRESENTATION_RELATIONSHIP('','',#{child_sr},#{parent_sr})"
            f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{idt})"
            "SHAPE_REPRESENTATION_RELATIONSHIP())"
        )
        self._w(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{rrwt},#{nauo_pds})")

    def _emit_assembly_root(self):
        """Root assembly PRODUCT + the nested NAUO tree (root → sub-assemblies →
        component occurrences), rebuilt from the per-solid instance paths. Falls back
        to a flat root→components tree when no parent paths were supplied."""
        self._tf = None  # placement axes below are emitted raw (no instance baking)
        axis = self._identity_axis()
        root_pd, root_sr = self._emit_assembly_prod(self.product_name, [axis])

        # Intermediate assembly nodes (shared by rep_id) get one PRODUCT each.
        node_pd: dict = {}
        node_sr: dict = {}
        for rep_id, nm in self._asm_nodes.items():
            node_pd[rep_id], node_sr[rep_id] = self._emit_assembly_prod(nm, [axis])

        idx = 1
        # sub-assembly node → its parent node (or root); identity relative transform
        for rep_id, nm in self._asm_nodes.items():
            parent = self._asm_parent.get(rep_id)
            ppd, psr = (node_pd[parent], node_sr[parent]) if parent in node_pd else (root_pd, root_sr)
            self._emit_nauo(idx, nm, ppd, psr, node_pd[rep_id], node_sr[rep_id])
            idx += 1
        # leaf occurrence → its parent assembly node (or root); occurrence placement
        for comp_pd, comp_sr, name, parent_rep, tf in self._instances:
            ppd, psr = (node_pd[parent_rep], node_sr[parent_rep]) if parent_rep in node_pd else (root_pd, root_sr)
            self._emit_nauo(idx, name, ppd, psr, comp_pd, comp_sr, tf=tf)
            idx += 1

    # -- the main entry point ----------------------------------------------- #
    def add_extrusion(self, ext: Extrusion, *, parent_path=None) -> int:
        if not self._began or self._ended:
            raise RuntimeError("add_extrusion() must be called between begin() and end()")

        normal = _unit(ext.normal)
        xdir = _unit(ext.xdir)
        ydir = _unit(_cross(normal, xdir))
        origin = ext.origin
        depth_vec = _scale(normal, ext.depth)

        def to3d_base(p2):
            return _add(origin, _add(_scale(xdir, p2[0]), _scale(ydir, p2[1])))

        def to3d_top(p2):
            return _add(to3d_base(p2), depth_vec)

        all_faces = []
        loops_built = []

        loops = [(ext.outer, True)] + [(inner, False) for inner in ext.inners]
        for segs, is_outer in loops:
            built = self._build_loop(segs, is_outer, to3d_base, to3d_top, normal, xdir)
            all_faces.extend(built["side_faces"])
            loops_built.append(built)

        top_loc = loops_built[0]["bpos_top"][0]
        bot_loc = loops_built[0]["bpos_base"][0]
        all_faces.append(self._cap(loops_built, top=True, loc=top_loc, normal=normal, ref=xdir))
        all_faces.append(self._cap(loops_built, top=False, loc=bot_loc, normal=normal, ref=xdir))

        shell = self._w(f"CLOSED_SHELL('',{self._refs(all_faces)})")
        name = _name_text(ext.name)
        brep = self._w(f"MANIFOLD_SOLID_BREP('{name}',#{shell})")

        if ext.color is not None:
            self._emit_color(brep, ext.color)

        if self.assembly:
            self._emit_component(brep, name, parent_path=parent_path)
        else:
            self._solids.append(brep)
        return brep

    def _component_product(self, brep_id, name):
        """Wrap a B-rep geometry item as a named component PRODUCT + its shape rep;
        return ``(product_definition_id, shape_representation_id)``."""
        axis = self._identity_axis()
        sr = self._w(f"ADVANCED_BREP_SHAPE_REPRESENTATION('{name}',(#{axis},#{brep_id}),#{self._geom_ctx})")
        product = self._w(f"PRODUCT('{name}','{name}','',(#{self._prod_ctx}))")
        self._w(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{product}))")
        pdf = self._w(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        pd = self._w(f"PRODUCT_DEFINITION('design','',#{pdf},#{self._pd_ctx})")
        pds = self._w(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")
        self._w(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{sr})")
        return pd, sr

    def _emit_component(self, brep_id, name, parent_path=None):
        """One component product + a single occurrence under its parent (or root).
        Used by the flat / baked ``add_brep`` + ``add_extrusion`` paths (transform
        already baked into the geometry, so the occurrence rides an identity NAUO)."""
        parent_rep = self._register_asm_path(parent_path)
        pd, sr = self._component_product(brep_id, name)
        self._instances.append((pd, sr, name, parent_rep, None))

    def _identity_axis(self):
        if self._ident_axis is None:
            o = self._pt((0.0, 0.0, 0.0))
            z = self._dir((0.0, 0.0, 1.0))
            x = self._dir((1.0, 0.0, 0.0))
            self._ident_axis = self._w(f"AXIS2_PLACEMENT_3D('',#{o},#{z},#{x})")
        return self._ident_axis

    # -- direct B-rep emission (imported shapes / pure shells / reader output) --- #
    def add_brep(
        self, g, *, name="shape", color=None, translate=(0.0, 0.0, 0.0), transform=None, parent_path=None, voids=()
    ):
        """Emit an arbitrary adapy B-rep geometry — ConnectedFaceSet / ClosedShell /
        OpenShell / ShellBasedSurfaceModel / AdvancedFace / FaceSurface — as STEP. The
        inverse of the streaming reader; covers imported shapes, thickness-less shells,
        and the per-solid geometry the native NGEOM reader yields (incl. analytic
        B-spline surfaces/curves and swept surfaces). Returns the top item id, or None
        if any face uses a surface/curve not yet emitted kernel-free (the shape is
        skipped wholesale, never partially emitted).

        ``transform`` is an optional row-major flat 16-tuple 4x4 instance placement
        (rotation or reflection + translation) — baked into the emitted points/directions
        so an instanced solid lands at its world pose. ``translate`` is the legacy
        translation-only shorthand; ``transform`` wins when both are given.

        ``parent_path`` is the solid's assembly breadcrumb above the leaf — a list
        of ``(rep_id, name)`` levels (root-first) — used to rebuild the nested
        PRODUCT tree in :meth:`end`. ``None`` places the component directly under
        the root assembly (flat). ``voids`` are the shells of closed cavities in ``g``, itself a shell then."""
        saved_tf, saved_t = self._tf, self._t
        if transform is not None:
            self._tf = tuple(float(x) for x in transform)
        elif any(translate):
            tx, ty, tz = translate
            self._tf = (
                1.0,
                0.0,
                0.0,
                float(tx),
                0.0,
                1.0,
                0.0,
                float(ty),
                0.0,
                0.0,
                1.0,
                float(tz),
                0.0,
                0.0,
                0.0,
                1.0,
            )
        else:
            self._tf = None
        self._t = (float(translate[0]), float(translate[1]), float(translate[2]))
        nm = _name_text(name or "shape")
        try:
            if voids:
                item = self._emit_shell_buffered(g, nm, color, voids=voids)
            else:
                item = self._emit_brep_geometry(g, nm, color)
        finally:
            self._tf, self._t = saved_tf, saved_t  # what is written next has a placement of its own
        if item is None:
            return None
        if self.assembly:
            self._emit_component(item, nm, parent_path=parent_path)
        else:
            self._solids.append(item)
        return item

    def _emit_brep_geometry(self, g, nm, color):
        """Emit a B-rep geometry item (+ optional colour) under the active instance
        transform ``self._tf``; return its id or None if unsupported. No product/
        assembly wrapping — shared by the flat ``add_brep`` and the instanced
        ``add_solid_instances``.

        Analytic tiers, tried in order — a CSG primitive (Sphere/Cone) that isn't a
        shell has an EXACT analytic B-rep, so tessellation is the last resort, never
        the response to "not directly a shell":

          1. ``g`` is already an analytic shell/face  → emit it directly.
          2. ``g`` is a swept solid                   → its exact or smooth B-rep.
          3. ``g`` is a CSG primitive                 → pure-Python primitive→B-rep.
          4.                                           → adacpp-native primitive→B-rep.
          5. a sweep tier 2 has no form for           → faceted (tessellated) B-rep.

        Every tier is buffered (a fresh ``StringIO`` swapped in, rolled back on
        failure) so a partial write from a tier whose Nth face is unsupported is
        discarded before the next tier runs."""
        self.refusal = None
        item = self._emit_shell_buffered(g, nm, color)
        if item is not None:
            return item

        from ada.geom.sweep_brep import SweepUnsupported, swept_solid_to_shell

        try:
            swept = swept_solid_to_shell(g)
        except SweepUnsupported as exc:
            self.refusal = str(exc)
            return self._emit_faceted_brep(g, nm, color) if _may_be_faceted(g) else None
        if swept is not None:
            return self._emit_shell_buffered(swept.outer, nm, color, voids=swept.voids)

        # CSG primitive solids (not shells): build their exact analytic B-rep shell —
        # pure-Python first (kernel-free / wasm), then the adacpp-native track — and
        # emit that. NEVER tessellate a shape that has an analytic form.
        from ada.geom.primitive_brep import (
            native_primitive_to_analytic_shell,
            primitive_to_analytic_shell,
        )

        for converter in (primitive_to_analytic_shell, native_primitive_to_analytic_shell):
            try:
                shell = converter(g)
            except Exception as exc:  # noqa: BLE001 - a converter must never sink the file
                logger.warning("ap242 primitive->brep converter %s failed for %r: %s", converter.__name__, nm, exc)
                shell = None
            if shell is None:
                continue
            item = self._emit_shell_buffered(shell, nm, color)
            if item is not None:
                return item

        return None

    def _emit_shell_buffered(self, g, nm, color, voids=()):
        """Emit ``g`` (a ClosedShell / ConnectedFaceSet / OpenShell /
        ShellBasedSurfaceModel / FaceBasedSurfaceModel / AdvancedFace / FaceSurface) into a fresh buffer so a
        partial write (a shell whose Nth face uses an unsupported surface writes the
        earlier faces before returning None) is rolled back wholesale. Returns the
        emitted item id, or None when ``g`` is not an analytic shell/face or a face is
        unsupported."""
        real_fh, saved_id = self.fh, self._id
        self.fh = io.StringIO()
        try:
            item = self._emit_analytic_shell(g, nm, color, voids)
        except Exception:  # noqa: BLE001 - discard the partial buffer, reclaim ids
            self.fh, self._id = real_fh, saved_id
            raise
        if item is None:
            self.fh, self._id = real_fh, saved_id
            return None
        buffered = self.fh.getvalue()
        self.fh = real_fh
        real_fh.write(buffered)
        return item

    def _emit_analytic_shell(self, g, nm, color, voids=()):
        """Emit an analytic B-rep shell/face (no primitive conversion, no buffering,
        no faceting) — the raw writer for the shapes ``_brep_surface`` covers. Returns
        the item id, or None if ``g`` is not such a shape or a face is unsupported."""
        import ada.geom.surfaces as su

        self._vcache = {}  # coord -> VERTEX_POINT id (shared across all faces)
        self._ecache = {}  # topological-edge key -> (EDGE_CURVE id, ...) for edge sharing
        # ConnectedFaceSet is what the streaming NGEOM reader yields for a STEP
        # solid (the shell of a MANIFOLD_SOLID_BREP); structurally identical to a
        # ClosedShell, so emit it the same way.
        if isinstance(g, (su.ClosedShell, su.ConnectedFaceSet)):
            faces = self._brep_faces(g.cfs_faces)
            if faces is None:
                return None
            shell = self._w(f"CLOSED_SHELL('',{self._refs(faces)})")
            holes = []
            for void in voids:
                faces = self._brep_faces(void.cfs_faces)
                if faces is None:
                    return None
                inner = self._w(f"CLOSED_SHELL('',{self._refs(faces)})")
                holes.append(self._w(f"ORIENTED_CLOSED_SHELL('',*,#{inner},.T.)"))
            if holes:
                item = self._w(f"BREP_WITH_VOIDS('{nm}',#{shell},{self._refs(holes)})")
            else:
                item = self._w(f"MANIFOLD_SOLID_BREP('{nm}',#{shell})")
        elif isinstance(g, su.OpenShell):
            faces = self._brep_faces(g.cfs_faces)
            if faces is None:
                return None
            shell = self._w(f"OPEN_SHELL('',{self._refs(faces)})")
            item = self._w(f"SHELL_BASED_SURFACE_MODEL('{nm}',(#{shell}))")
        elif isinstance(g, su.ShellBasedSurfaceModel):
            shell_ids = []
            for sh in g.sbsm_boundary:
                faces = self._brep_faces(sh.cfs_faces)
                if faces is None:
                    return None
                kw = "CLOSED_SHELL" if isinstance(sh, su.ClosedShell) else "OPEN_SHELL"
                shell_ids.append(self._w(f"{kw}('',{self._refs(faces)})"))
            if not shell_ids:
                return None
            item = self._w(f"SHELL_BASED_SURFACE_MODEL('{nm}',{self._refs(shell_ids)})")
        elif isinstance(g, su.FaceBasedSurfaceModel):
            shell_ids = []
            for face_set in g.fbsm_faces:
                faces = self._brep_faces(face_set.cfs_faces)
                if faces is None:
                    return None
                shell_ids.append(self._w(f"OPEN_SHELL('',{self._refs(faces)})"))
            if not shell_ids:
                return None
            item = self._w(f"SHELL_BASED_SURFACE_MODEL('{nm}',{self._refs(shell_ids)})")
        elif isinstance(g, (su.AdvancedFace, su.FaceSurface)):
            faces = self._brep_faces([g])
            if faces is None:
                return None
            shell = self._w(f"OPEN_SHELL('',{self._refs(faces)})")
            item = self._w(f"SHELL_BASED_SURFACE_MODEL('{nm}',(#{shell}))")
        else:
            return None

        self.surface_models += not isinstance(g, (su.ClosedShell, su.ConnectedFaceSet))
        if color is not None:
            self._emit_color(item, color)
        return item

    def _tessellate_solid(self, g):
        """Tessellate an ``ada.geom`` solid to ``(world_points, tri_indices)`` via the
        adacpp NGEOM/libtess2 pipeline. Requires the adacpp ``SweepN`` / ``tessellate_sweep``
        support (the alignment-sweep overlay) for FixedReferenceSweptAreaSolid; falls back to
        skip on builds without it. ``world_points`` is an (N,3) list of float
        triples already carrying the active instance transform ``self._tf``; ``tri_
        indices`` an (M,3) list of int triples. Returns ``(None, None)`` if adacpp is
        unavailable or the solid yields no triangles."""

        try:
            from ada.cad import active_backend
        except Exception:  # noqa: BLE001
            return None, None
        backend = active_backend()
        fn = getattr(backend, "tessellate_stream", None)
        if fn is None:
            return None, None
        from ada.cad.registry import stream_tess_defaults

        defl, ang = stream_tess_defaults()
        try:
            mesh = fn([("0", g)], pipeline="libtess2", deflection=defl, angular_deg=ang)
        except Exception as exc:  # noqa: BLE001 - tessellation can't cover this solid
            logger.warning("faceted-brep tessellation failed (%s); skipping", exc)
            return None, None
        pos = mesh.positions
        idx = mesh.indices
        if pos is None or idx is None or len(idx) < 3:
            return None, None
        flat_pos = [float(v) for v in (pos.ravel() if hasattr(pos, "ravel") else pos)]
        flat_idx = [int(v) for v in (idx.ravel() if hasattr(idx, "ravel") else idx)]
        pts = [(flat_pos[3 * i], flat_pos[3 * i + 1], flat_pos[3 * i + 2]) for i in range(len(flat_pos) // 3)]
        wpts = [self._tp(p) for p in pts]
        tris = [(flat_idx[k], flat_idx[k + 1], flat_idx[k + 2]) for k in range(0, len(flat_idx) - 2, 3)]
        return wpts, tris

    def _emit_faceted_brep(self, g, nm, color):
        """Emit a solid the analytic writers can't author kernel-free as one faceted
        MANIFOLD_SOLID_BREP: tessellate via the NGEOM/libtess2 path and write a planar
        ADVANCED_FACE per triangle (shared VERTEX_POINTs + EDGE_CURVEs). Points are
        pre-baked to world by :meth:`_tessellate_solid`, so the low-level direction/
        point helpers must NOT re-apply ``self._tf`` — it is cleared for the duration.
        Returns the brep id, or None if tessellation is unavailable / degenerate."""
        wpts, tris = self._tessellate_solid(g)
        if wpts is None:
            return None
        if self._mirrored():
            tris = [(i0, i2, i1) for i0, i1, i2 in tris]  # the normal of a triangle comes from the order of its corners
        saved_tf, saved_t = self._tf, self._t
        self._tf, self._t = None, (0.0, 0.0, 0.0)  # points already world; emit raw
        try:
            # libtess2 yields an UNWELDED mesh (each triangle owns 3 fresh indices),
            # so share by quantised coordinate, not index — adjacent triangles then
            # reference one VERTEX_POINT/EDGE_CURVE, giving a watertight CLOSED_SHELL
            # (~3x fewer entities than per-triangle duplication).
            vmap: dict = {}  # quantised coord -> VERTEX_POINT id
            vpt: dict = {}  # VERTEX_POINT id -> representative point
            ecache: dict = {}  # (lo_vid, hi_vid) -> EDGE_CURVE id
            faces = []

            def welded_vid(p):
                key = (round(p[0], 6), round(p[1], 6), round(p[2], 6))
                vid = vmap.get(key)
                if vid is None:
                    vid = self._vertex(self._pt(p))
                    vmap[key] = vid
                    vpt[vid] = p
                return vid

            def oriented_edge(pa, pb):
                va, vb = welded_vid(pa), welded_vid(pb)
                if va == vb:
                    return None  # collapsed edge (coincident corners)
                lo, hi = (va, vb) if va < vb else (vb, va)
                eid = ecache.get((lo, hi))
                if eid is None:
                    eid = self._line_edge(lo, vpt[lo], hi, vpt[hi])
                    ecache[(lo, hi)] = eid
                return self._oriented(eid, va < vb)

            for i0, i1, i2 in tris:
                p0, p1, p2 = wpts[i0], wpts[i1], wpts[i2]
                normal = _cross(_sub(p1, p0), _sub(p2, p0))
                if _norm(normal) <= 1e-12:
                    continue  # degenerate triangle -> no valid planar face
                oes = [oriented_edge(p0, p1), oriented_edge(p1, p2), oriented_edge(p2, p0)]
                if None in oes:
                    continue  # a collapsed edge -> not a valid triangular loop
                plane_id = self._plane(p0, _unit(normal), _unit_or(_sub(p1, p0)))
                loop = self._edge_loop(oes)
                bound = self._w(f"FACE_OUTER_BOUND('',#{loop},.T.)")
                faces.append(self._w(f"ADVANCED_FACE('',(#{bound}),#{plane_id},.T.)"))
        finally:
            self._tf, self._t = saved_tf, saved_t
        if not faces:
            return None
        shell = self._w(f"CLOSED_SHELL('',{self._refs(faces)})")
        item = self._w(f"MANIFOLD_SOLID_BREP('{nm}',#{shell})")
        if color is not None:
            self._emit_color(item, color)
        self.faceted_solids += 1
        return item

    def add_solid_instances(self, g, *, name="shape", color=None, instances=(), voids=()):
        """Emit one solid's geometry ONCE in LOCAL coordinates and place it via one
        NAUO per instance — true STEP assembly instancing (the shared product is
        reached N times, each occurrence carrying its own world placement). This is
        the streaming-reader path: compact files, hierarchy + placement round-trip.

        ``instances`` is a list of ``(transform, parent_path)`` — ``transform`` a
        row-major flat-16 4x4 world placement (or None = identity), ``parent_path``
        the ``(rep_id, name)`` breadcrumb above the leaf (or None = under root).
        ``voids`` are the shells of closed cavities in ``g``, itself a shell then.
        Returns the number of instances emitted, or 0 if the geometry is unsupported."""
        if not self.assembly:
            raise RuntimeError("add_solid_instances requires assembly=True")
        mirrored = [(tf, path) for tf, path in instances if _mirrors(tf)]
        if mirrored:  # no STEP placement says that: each has geometry of its own
            rest = [(tf, path) for tf, path in instances if not _mirrors(tf)]
            count = self.add_solid_instances(g, name=name, color=color, instances=rest, voids=voids) if rest else 0
            for tf, path in mirrored:
                try:
                    item = self.add_brep(g, name=name, color=color, transform=tf, parent_path=path, voids=voids)
                except Exception as exc:  # noqa: BLE001 - as below, one bad solid shouldn't sink the file
                    logger.warning("ap242 add_solid_instances skipped %r: %s", name, exc)
                    item = None
                count += item is not None
            return count
        self._tf = None  # geometry is emitted in local coords; placement rides the NAUO
        nm = _name_text(name or "shape")
        self._identity_axis()  # pre-create on the real fh so a rolled-back solid can't strand it

        # Transactional per-solid emission: buffer the solid's geometry + product so a
        # malformed solid (e.g. a degenerate edge) is skipped wholesale rather than
        # leaving a half-written entity that corrupts the whole streamed file.
        real_fh, saved_id = self.fh, self._id
        self.fh = io.StringIO()
        try:
            if voids:
                item = self._emit_shell_buffered(g, nm, color, voids=voids)
            else:
                item = self._emit_brep_geometry(g, nm, color)
            if item is None:
                self.fh, self._id = real_fh, saved_id
                return 0
            pd, sr = self._component_product(item, nm)
        except Exception as exc:  # noqa: BLE001 - one bad solid shouldn't sink the file
            self.fh, self._id = real_fh, saved_id  # discard the partial buffer + reclaim ids
            logger.warning("ap242 add_solid_instances skipped %r: %s", name, exc)
            return 0
        buffered = self.fh.getvalue()
        self.fh = real_fh
        real_fh.write(buffered)
        for tf, parent_path in instances:
            parent_rep = self._register_asm_path(parent_path)
            self._instances.append((pd, sr, nm, parent_rep, tuple(tf) if tf is not None else None))
        return len(instances)

    def add_baked_instances(self, g, *, name="shape", color=None, transforms=(), parent_path=None) -> int:
        """Emit one component per world 4x4 in ``transforms``, each BAKED into a faceted
        MANIFOLD_SOLID_BREP whose planar faces are recomputed from the transformed points — so
        ANY affine (including the non-uniform-scale mapped-item transforms an IfcMappedItem carries)
        is represented losslessly. This mirrors adacpp's step_emit "bake per-instance geometry"
        (a scale/shear can't ride a rotation-only STEP placement, and NAUO/AXIS2_PLACEMENT is
        rigid-only), so it is the transform-preserving path for mapped/instanced shapes that the
        analytic ``add_extrusion``/``add_brep`` writers can't place. Returns the number emitted.

        ``transforms`` is a list of row-major flat-16 4x4 world matrices (``None`` = identity)."""
        nm = _name_text(name or "shape")
        saved_tf, saved_t = getattr(self, "_tf", None), getattr(self, "_t", (0.0, 0.0, 0.0))
        emitted = 0
        for m in transforms:
            self._tf = tuple(float(x) for x in m) if m is not None else None
            self._t = (0.0, 0.0, 0.0)
            try:
                item = self._emit_faceted_brep(g, nm, color)  # bakes self._tf into world points
            except Exception as exc:  # noqa: BLE001 - one bad instance shouldn't sink the file
                logger.warning("ap242 add_baked_instances skipped %r: %s", name, exc)
                item = None
            finally:
                self._tf, self._t = saved_tf, saved_t
            if item is None:
                continue
            if self.assembly:
                self._emit_component(item, nm, parent_path=parent_path)
            else:
                self._solids.append(item)
            emitted += 1
        return emitted

    def _register_asm_path(self, parent_path) -> int | None:
        """Register the intermediate assembly nodes of ``parent_path`` (root-first
        ``(rep_id, name)`` levels) and their parent edges; return the rep_id of the
        deepest node (the leaf component's direct parent), or None for a flat solid."""
        if not parent_path:
            return None
        prev = None
        for level in parent_path:
            rep_id = level[0] if isinstance(level, (tuple, list)) else level
            nm = _name_text(level[1] if (isinstance(level, (tuple, list)) and level[1]) else f"asm_{rep_id}")
            if rep_id not in self._asm_nodes:
                self._asm_nodes[rep_id] = nm
                self._asm_parent[rep_id] = prev
            prev = rep_id
        return prev

    def _brep_faces(self, faces):
        out = []
        for f in faces:
            fid = self._brep_face(f)
            if fid is None:
                return None  # unsupported face -> abort the whole shape
            out.append(fid)
        return out or None

    def _brep_face(self, face):
        import ada.geom.curves as cu
        import ada.geom.surfaces as su

        # AdvancedFace and FaceSurface are structurally identical (same
        # face_surface / bounds / same_sense); the streaming NGEOM reader yields
        # FaceSurface, OCC-read shapes yield AdvancedFace — accept both.
        if not isinstance(face, (su.AdvancedFace, su.FaceSurface)):
            return None
        surface = face.face_surface
        if isinstance(surface, su.SurfaceOfRevolution):
            from ada.geom.revolution_seam import with_seam_off_the_face

            surface = with_seam_off_the_face(surface, face.bounds)
        surf = self._brep_surface(surface)
        if surf is None:
            return None
        # A mirror turns every loop round as seen against the mirrored normal of the face. That normal comes with the
        # surface, but for the two kinds that have it from the directions of their parameters.
        mirrored = self._mirrored()
        same_sense = bool(face.same_sense)
        if mirrored and isinstance(face.face_surface, (su.BSplineSurfaceWithKnots, su.SurfaceOfLinearExtrusion)):
            same_sense = not same_sense
        bounds = []
        for i, fb in enumerate(face.bounds):
            loop = self._brep_loop(fb.bound)
            if loop is None:
                return None
            # A single-vertex (pole) loop is never an outer wire bound — a whole
            # sphere's spherical face carries just a FACE_BOUND(VERTEX_LOOP).
            is_vertex = isinstance(fb.bound, cu.VertexLoop)
            kw = "FACE_OUTER_BOUND" if (i == 0 and not is_vertex) else "FACE_BOUND"
            bounds.append(self._w(f"{kw}('',#{loop},{'.T.' if bool(fb.orientation) != mirrored else '.F.'})"))
        if not bounds:
            return None
        return self._w(f"ADVANCED_FACE('',{self._refs(bounds)},#{surf},{'.T.' if same_sense else '.F.'})")

    def _brep_surface(self, s):
        import ada.geom.surfaces as su

        # Free-form / swept surfaces have no (or a null) AXIS2_PLACEMENT — dispatch
        # before the placement-based analytic primitives below (rational subclasses
        # base; swept surfaces carry their profile curve + sweep axis instead).
        if isinstance(s, su.BSplineSurfaceWithKnots):
            return self._bspline_surface(s)
        if isinstance(s, su.SurfaceOfLinearExtrusion):
            crv = self._geom_curve(s.swept_curve)
            if crv is None:
                return None
            vec = self._w(f"VECTOR('',#{self._dir(s.extrusion_direction)},{self._r(s.depth or 1.0)})")
            return self._w(f"SURFACE_OF_LINEAR_EXTRUSION('',#{crv},#{vec})")
        if isinstance(s, su.SurfaceOfRevolution):
            crv = self._geom_curve(s.swept_curve)
            if crv is None:
                return None
            ap = s.axis_position
            ax1 = self._axis1(self._tp(ap.location), _axis_or(ap.axis, (0, 0, 1)))
            return self._w(f"SURFACE_OF_REVOLUTION('',#{crv},#{ax1})")

        p = getattr(s, "position", None)
        if p is None:
            return None
        loc = self._tp(p.location)
        axis = _axis_or(p.axis, (0, 0, 1))
        ref = _axis_or(p.ref_direction, (1, 0, 0))
        if isinstance(s, su.Plane):
            return self._plane(loc, axis, ref)
        if isinstance(s, su.CylindricalSurface):
            return self._cylinder(loc, axis, ref, s.radius)
        if isinstance(s, su.ConicalSurface):
            return self._conical(loc, axis, ref, s.radius, s.semi_angle)
        if isinstance(s, su.SphericalSurface):
            return self._spherical(loc, axis, ref, s.radius)
        if isinstance(s, su.ToroidalSurface):
            return self._toroidal(loc, axis, ref, s.major_radius, s.minor_radius)
        return None  # B-spline / profile surfaces not yet emitted kernel-free

    def _brep_loop(self, loop):
        import ada.geom.curves as cu

        if isinstance(loop, cu.VertexLoop):
            # A single-vertex loop — the degenerate boundary of a fully-closed
            # periodic face (a whole sphere), anchoring its pole point.
            return self._w(f"VERTEX_LOOP('',#{self._vfor(loop.loop_vertex)})")
        if isinstance(loop, cu.EdgeLoop):
            oriented = []
            for oe in loop.edge_list:
                oid = self._brep_oriented(oe)
                if oid is None:
                    return None
                oriented.append(oid)
            return self._edge_loop(oriented) if oriented else None
        if isinstance(loop, cu.PolyLoop):
            pts = loop.polygon
            if len(pts) < 2:
                return None
            oriented = []
            n = len(pts)
            for i in range(n):
                a, b = pts[i], pts[(i + 1) % n]
                va, vb = self._vfor(a), self._vfor(b)
                pa, pb = self._tp(a), self._tp(b)
                # PolyLoop has no EdgeCurve objects to key on; a straight line between
                # two vertices is unique, so a geometric vertex-pair key shares it
                # safely with an adjacent face (no arc-collision concern for lines).
                key = ("L", min(va, vb), max(va, vb))
                oriented.append(
                    self._shared_oriented(
                        key, va, vb, va, pa, vb, pb, lambda v0, p0, v1, p1: self._line_edge(v0, p0, v1, p1)
                    )
                )
            return self._edge_loop(oriented)
        return None

    def _brep_oriented(self, oe):
        """Emit one ORIENTED_EDGE, sharing the underlying EDGE_CURVE with any
        adjacent face that already emitted the same topological edge — what makes
        the shell a watertight solid OCC accepts (each edge bounds exactly 2 faces).
        Returns the ORIENTED_EDGE id, or None for an unsupported edge geometry."""
        import ada.geom.curves as cu

        ec = getattr(oe, "edge_element", oe)
        if not isinstance(ec, cu.EdgeCurve):
            return None
        g = ec.edge_geometry
        # The EDGE_CURVE is emitted once in ec.start->ec.end direction; the per-face
        # ORIENTED_EDGE flag is computed from the loop's traversal (oe.start->oe.end).
        # A None edge_geometry is a straight line: the NGEOM round-trip (and thus the
        # native StepNgeomStream reader) drops the redundant Line for straight edges,
        # storing only the endpoints — emit it as a LINE through ec.start->ec.end.
        if g is None or isinstance(g, cu.Line):

            def emit(v0, p0, v1, p1):
                return self._line_edge(v0, p0, v1, p1)

        elif isinstance(g, cu.Circle):
            pos = g.position

            def emit(v0, p0, v1, p1):
                return self._arc_edge(
                    v0,
                    p0,
                    v1,
                    p1,
                    self._tp(pos.location),
                    _axis_or(pos.ref_direction, (1, 0, 0)),
                    g.radius,
                    ec.same_sense,
                    self._turn_axis(pos),
                )

        elif isinstance(g, cu.Ellipse):
            pos = g.position

            def emit(v0, p0, v1, p1):
                return self._ellipse_edge(
                    v0,
                    v1,
                    self._tp(pos.location),
                    _axis_or(pos.ref_direction, (1, 0, 0)),
                    self._turn_axis(pos),
                    g.semi_axis1,
                    g.semi_axis2,
                    ec.same_sense,
                )

        elif isinstance(g, cu.BSplineCurveWithKnots):
            # Free-form trimming edge — emit the basis B-spline curve (rational
            # subclass handled inside). EDGE_CURVE orientation follows ec.same_sense.
            def emit(v0, p0, v1, p1):
                crv = self._bspline_curve(g)
                return self._w(f"EDGE_CURVE('',#{v0},#{v1},#{crv},{'.T.' if ec.same_sense else '.F.'})")

        else:
            return None  # unsupported edge geometry

        # Key by the EDGE_CURVE's VALUE, not the ec object's identity: the Python
        # reader memoises shared edges into one object, but NGEOM-hydrated trees
        # (native reader / lazy ShapeStore) re-decode one EdgeCurve object per
        # referencing face — identity keying would emit duplicate EDGE_CURVEs and
        # the shell would read back with free edges (no solid). The value key is the
        # raw emit direction (unnormalised — two complementary arcs of one circle
        # run opposite ways), the underlying curve's signature (arcs of one circle
        # share endpoints; the signature alone doesn't split them, direction and
        # t-range do), the trim range, and same_sense.
        ts, te = getattr(oe, "t_start", None), getattr(oe, "t_end", None)
        key = (
            self._vfor(ec.start),
            self._vfor(ec.end),
            _edge_curve_value_sig(g),
            _half_turn_axis(ec, g),
            bool(ec.same_sense),
            None if ts is None else (min(ts, te), max(ts, te)),
        )
        return self._shared_oriented(
            key,
            self._vfor(oe.start),
            self._vfor(oe.end),  # loop traversal direction
            self._vfor(ec.start),
            self._tp(ec.start),
            self._vfor(ec.end),
            self._tp(ec.end),  # EDGE_CURVE emit dir
            emit,
            closed_sense=bool(oe.orientation) if self.closed_edge_flags else True,
        )

    def _shared_oriented(self, key, t0, t1, e0, pe0, e1, pe1, emit, closed_sense=True):
        """Reuse (or emit once) the EDGE_CURVE identified by ``key`` and wrap it in an
        ORIENTED_EDGE. ``(t0, t1)`` is how THIS loop walks the edge; the flag is .T.
        iff that matches the EDGE_CURVE's emitted direction. ``emit(v0,p0,v1,p1)``
        writes a fresh EDGE_CURVE in e0->e1 direction."""
        cached = self._ecache.get(key)
        if cached is None:
            edge_id = emit(e0, pe0, e1, pe1)
            self._ecache[key] = (edge_id, e0, e1)
            ev0, ev1 = e0, e1
        else:
            edge_id, ev0, ev1 = cached
        if ev0 == ev1:
            return self._oriented(edge_id, closed_sense)
        return self._oriented(edge_id, t0 == ev0 and t1 == ev1)

    def _vfor(self, p):
        tp = self._tp(p)
        key = (round(tp[0], 9), round(tp[1], 9), round(tp[2], 9))
        vid = self._vcache.get(key)
        if vid is None:
            vid = self._vertex(self._pt(tp))
            self._vcache[key] = vid
        return vid

    def _tp(self, p):
        # Active instance placement: full 4x4 affine (row-major flat 16-tuple) when
        # an instance carries rotation, else the legacy translate-only offset. Pure
        # Python (no numpy) so the streaming writer still runs in the slim worker.
        m = getattr(self, "_tf", None)
        x, y, z = float(p[0]), float(p[1]), float(p[2])
        if m is not None:
            return (
                m[0] * x + m[1] * y + m[2] * z + m[3],
                m[4] * x + m[5] * y + m[6] * z + m[7],
                m[8] * x + m[9] * y + m[10] * z + m[11],
            )
        t = getattr(self, "_t", (0.0, 0.0, 0.0))
        return (x + t[0], y + t[1], z + t[2])

    def _td(self, v):
        """Rotate a direction by the active instance placement's rotation block
        (no translation), renormalised. Identity when no 4x4 transform is set."""
        m = getattr(self, "_tf", None)
        if m is None:
            return (float(v[0]), float(v[1]), float(v[2]))
        x, y, z = float(v[0]), float(v[1]), float(v[2])
        rx = m[0] * x + m[1] * y + m[2] * z
        ry = m[4] * x + m[5] * y + m[6] * z
        rz = m[8] * x + m[9] * y + m[10] * z
        n = math.sqrt(rx * rx + ry * ry + rz * rz)
        if n == 0.0:
            return (x, y, z)
        return (rx / n, ry / n, rz / n)

    def _mirrored(self) -> bool:
        return _mirrors(self._tf)

    def _turn_axis(self, position):
        """The axis a circle or ellipse is written with. STEP's frames are right-handed, so a mirrored one runs the
        other way round its mirrored axis, and as before round the opposite."""
        axis = _axis_or(position.axis, (0, 0, 1))
        return [-c for c in axis] if self._mirrored() else axis

    # -- loop / face construction ------------------------------------------- #
    def _build_loop(self, segs, is_outer, to3d_base, to3d_top, normal, xdir):
        n = len(segs)
        verts2d = [s.start for s in segs]
        bpos_base = [to3d_base(p) for p in verts2d]
        bpos_top = [to3d_top(p) for p in verts2d]
        bpid = [self._pt(p) for p in bpos_base]
        tpid = [self._pt(p) for p in bpos_top]
        bv = [self._vertex(i) for i in bpid]
        tv = [self._vertex(i) for i in tpid]

        eb = [None] * n
        et = [None] * n
        ve = [None] * n
        for i in range(n):
            ve[i] = self._line_edge(bv[i], bpos_base[i], tv[i], bpos_top[i])

        side_faces = []
        for i, seg in enumerate(segs):
            j = (i + 1) % n
            if seg.kind == "line":
                eb[i] = self._line_edge(bv[i], bpos_base[i], bv[j], bpos_base[j])
                et[i] = self._line_edge(tv[i], bpos_top[i], tv[j], bpos_top[j])
                tangent = _unit(_sub(bpos_base[j], bpos_base[i]))
                out_n = _unit(_cross(tangent, normal))
                surf = self._plane(bpos_base[i], out_n, tangent)
                face_sense = True
            elif seg.kind == "arc":
                c2 = _arc_center_2d(seg.start, seg.mid, seg.end)
                radius = math.hypot(seg.start[0] - c2[0], seg.start[1] - c2[1])
                ccw = _arc_is_ccw(seg.start, seg.mid, seg.end, c2)
                c3_base = to3d_base(c2)
                c3_top = to3d_top(c2)
                eb[i] = self._arc_edge(bv[i], bpos_base[i], bv[j], bpos_base[j], c3_base, xdir, radius, ccw, normal)
                et[i] = self._arc_edge(tv[i], bpos_top[i], tv[j], bpos_top[j], c3_top, xdir, radius, ccw, normal)
                surf = self._cylinder(c3_base, normal, xdir, radius)
                face_sense = is_outer
            elif seg.kind == "spline":
                # Analytic B-spline side face: the boundary spline (base + top edges) swept along the
                # extrusion vector as a SURFACE_OF_LINEAR_EXTRUSION. The spline is clamped with its end
                # control points snapped to the corners, so cps_base[0]/[-1] coincide with bv[i]/bv[j].
                sp = seg.spline
                cps_base = [to3d_base(_xy(cp)) for cp in sp.control_points_list]
                cps_top = [to3d_top(_xy(cp)) for cp in sp.control_points_list]
                eb[i] = self._bspline_edge(bv[i], bv[j], cps_base, sp)
                et[i] = self._bspline_edge(tv[i], tv[j], cps_top, sp)
                delta = _sub(to3d_top((0.0, 0.0)), to3d_base((0.0, 0.0)))  # = depth_vec
                mag = math.sqrt(_dot(delta, delta))
                swept = self._bspline_basis_from_cps(cps_base, sp)
                vec = self._w(f"VECTOR('',#{self._dir(_unit(delta))},{self._r(mag)})")
                surf = self._w(f"SURFACE_OF_LINEAR_EXTRUSION('',#{swept},#{vec})")
                face_sense = is_outer
            else:
                raise ValueError(f"unknown segment kind {seg.kind!r}")

            loop = self._edge_loop(
                [
                    self._oriented(eb[i], True),
                    self._oriented(ve[j], True),
                    self._oriented(et[i], False),
                    self._oriented(ve[i], False),
                ]
            )
            bound = self._w(f"FACE_OUTER_BOUND('',#{loop},.T.)")
            flag = ".T." if face_sense else ".F."
            side_faces.append(self._w(f"ADVANCED_FACE('',(#{bound}),#{surf},{flag})"))

        return {
            "is_outer": is_outer,
            "eb": eb,
            "et": et,
            "bpos_base": bpos_base,
            "bpos_top": bpos_top,
            "side_faces": side_faces,
        }

    def _cap(self, loops_built, *, top, loc, normal, ref):
        axis = normal if top else _scale(normal, -1.0)
        surf = self._plane(loc, axis, ref)

        bounds = []
        for built in loops_built:
            edges = built["et"] if top else built["eb"]
            n = len(edges)
            if top:
                oriented = [self._oriented(edges[i], True) for i in range(n)]
            else:
                oriented = [self._oriented(edges[i], False) for i in range(n - 1, -1, -1)]
            loop = self._edge_loop(oriented)
            if built["is_outer"]:
                bounds.insert(0, self._w(f"FACE_OUTER_BOUND('',#{loop},.T.)"))
            else:
                bounds.append(self._w(f"FACE_BOUND('',#{loop},.T.)"))

        return self._w(f"ADVANCED_FACE('',{self._refs(bounds)},#{surf},.T.)")

    # -- styling ------------------------------------------------------------ #
    def _emit_color(self, brep_id, rgb):
        r, g, b = rgb
        col = self._w(f"COLOUR_RGB('',{self._r(r)},{self._r(g)},{self._r(b)})")
        fac = self._w(f"FILL_AREA_STYLE_COLOUR('',#{col})")
        fas = self._w(f"FILL_AREA_STYLE('',(#{fac}))")
        ssfa = self._w(f"SURFACE_STYLE_FILL_AREA(#{fas})")
        sss = self._w(f"SURFACE_SIDE_STYLE('',(#{ssfa}))")
        ssu = self._w(f"SURFACE_STYLE_USAGE(.BOTH.,#{sss})")
        psa = self._w(f"PRESENTATION_STYLE_ASSIGNMENT((#{ssu}))")
        si = self._w(f"STYLED_ITEM('color',(#{psa}),#{brep_id})")
        self._styled.append(si)


# --------------------------------------------------------------------------- #
# Loop builders (also usable directly without adapy geometry)
# --------------------------------------------------------------------------- #
def polygon_loop(points2d):
    n = len(points2d)
    return [Seg("line", points2d[i], points2d[(i + 1) % n]) for i in range(n)]


def circle_loop(center, radius, *, ccw=True):
    cx, cy = center
    right = (cx + radius, cy)
    left = (cx - radius, cy)
    top = (cx, cy + radius)
    bot = (cx, cy - radius)
    if ccw:
        return [Seg("arc", right, left, mid=top), Seg("arc", left, right, mid=bot)]
    return [Seg("arc", right, left, mid=bot), Seg("arc", left, right, mid=top)]


# --------------------------------------------------------------------------- #
# adapy geometry -> Extrusion IR
# --------------------------------------------------------------------------- #
def _xy(p):
    return (float(p[0]), float(p[1]))


def _signed_area(segs):
    a = 0.0
    for s in segs:
        a += s.start[0] * s.end[1] - s.end[0] * s.start[1]
    return 0.5 * a


def _reverse_bspline(c):
    """Reverse a clamped B-spline's parametrization: reverse control points/weights and mirror the
    knot vector, so the curve now runs end->start with an unchanged shape."""
    from ada.geom.curves import RationalBSplineCurveWithKnots

    total = c.knots[0] + c.knots[-1]
    common = dict(
        degree=c.degree,
        control_points_list=list(reversed(c.control_points_list)),
        curve_form=c.curve_form,
        closed_curve=c.closed_curve,
        self_intersect=c.self_intersect,
        knot_multiplicities=list(reversed(c.knot_multiplicities)),
        knots=[total - k for k in reversed(c.knots)],
        knot_spec=c.knot_spec,
    )
    if isinstance(c, RationalBSplineCurveWithKnots):
        return RationalBSplineCurveWithKnots(weights_data=list(reversed(c.weights_data)), **common)
    return type(c)(**common)


def _reverse(segs):
    return [
        Seg(s.kind, s.end, s.start, s.mid, spline=_reverse_bspline(s.spline) if s.spline is not None else None)
        for s in reversed(segs)
    ]


def _orient(segs, *, ccw):
    if (_signed_area(segs) > 0.0) != ccw:
        return _reverse(segs)
    return segs


def _curve_to_segs(curve, *, is_outer):
    """Translate one adapy 2D profile curve into a closed list[Seg], or None."""
    from ada.geom.curves import (
        ArcLine,
        BSplineCurveWithKnots,
        Circle,
        Edge,
        IndexedPolyCurve,
        PolyLine,
        PolyLoop,
    )

    if isinstance(curve, Circle):
        return circle_loop(_xy(curve.position.location), float(curve.radius), ccw=is_outer)

    if isinstance(curve, (PolyLine, PolyLoop)):
        raw = curve.points if isinstance(curve, PolyLine) else curve.polygon
        pts = []
        for p in raw:
            xy = _xy(p)
            if not pts or abs(xy[0] - pts[-1][0]) > 1e-12 or abs(xy[1] - pts[-1][1]) > 1e-12:
                pts.append(xy)
        if len(pts) >= 2 and abs(pts[-1][0] - pts[0][0]) <= 1e-12 and abs(pts[-1][1] - pts[0][1]) <= 1e-12:
            pts.pop()
        if len(pts) < 3:
            logger.warning("degenerate %s with %d distinct point(s)", type(curve).__name__, len(pts))
            return None
        return _orient(polygon_loop(pts), ccw=is_outer)

    if isinstance(curve, IndexedPolyCurve):
        segs = []
        for seg in curve.segments:
            if isinstance(seg, Edge):
                segs.append(Seg("line", _xy(seg.start), _xy(seg.end)))
            elif isinstance(seg, ArcLine):
                segs.append(Seg("arc", _xy(seg.start), _xy(seg.end), mid=_xy(seg.midpoint)))
            elif isinstance(seg, BSplineCurveWithKnots):
                # Analytic B-spline boundary edge: a B_SPLINE_CURVE_WITH_KNOTS EDGE_CURVE with a
                # SURFACE_OF_LINEAR_EXTRUSION side face (built in _build_loop). The profile spline is
                # clamped with its endpoints snapped to the corners, so its first/last control points
                # ARE the edge vertices. Validated by an OCC round-trip (test_write_step_stream).
                cps = seg.control_points_list
                segs.append(Seg("spline", _xy(cps[0]), _xy(cps[-1]), spline=seg))
            else:
                logger.warning("unhandled poly-curve segment %s", type(seg).__name__)
                return None
        return _orient(segs, ccw=is_outer)

    logger.warning("unhandled profile curve type %s", type(curve).__name__)
    return None


def _transform_extrusion(ext, W):
    """Apply a world affine 4x4 ``W`` to an :class:`Extrusion`, returning a NEW analytic Extrusion
    (exact planar faces + line/arc edges — no tessellation), or None when the transform can't be
    carried analytically (an oblique extrude vector under shear, or a circular arc that a
    non-uniform in-plane scale would turn elliptic). The caller then facet-bakes that instance.

    The profile's own 2D coordinates absorb the linear map: each 2D point is lifted to 3D in the
    source frame, mapped by ``W``'s rotation/scale, and re-projected into a fresh orthonormal frame
    fitted to the transformed profile plane — so a rotation, a uniform, or an axis-aligned
    non-uniform scale (the common mapped-instance case) all stay a valid ExtrudedAreaSolid."""
    import numpy as np

    Wm = np.asarray(W, dtype=float)
    R = Wm[:3, :3]
    o = np.asarray(ext.origin, dtype=float)
    xd = np.asarray(ext.xdir, dtype=float)
    nd = np.asarray(ext.normal, dtype=float)
    yd = np.cross(nd, xd)

    # The transformed profile plane's normal is cross(R@xd, R@yd) — NOT R@nd (that only coincides
    # for axis-aligned scale/rotation; a shear tilts the plane while leaving R@nd unchanged).
    tx, ty = R @ xd, R @ yd
    n2 = np.cross(tx, ty)
    if np.linalg.norm(n2) < 1e-12:
        return None
    n_hat = n2 / np.linalg.norm(n2)
    x_hat = tx - np.dot(tx, n_hat) * n_hat
    if np.linalg.norm(x_hat) < 1e-9:
        return None
    x_hat /= np.linalg.norm(x_hat)
    y_hat = np.cross(n_hat, x_hat)

    # add_extrusion extrudes along `normal` by `depth`; the mapped extrude vector must stay ~parallel
    # to the transformed plane normal (no oblique-prism support here) → else facet-fallback.
    ev = R @ (float(ext.depth) * nd)
    depth2 = float(np.dot(ev, n_hat))
    if np.linalg.norm(ev - depth2 * n_hat) > 1e-6 * (abs(depth2) + 1.0):
        return None
    if depth2 < 0:  # extrude flipped → flip the frame so depth stays positive (add_extrusion req.)
        n_hat, y_hat, depth2 = -n_hat, -y_hat, -depth2
    if depth2 <= 1e-12:
        return None

    # A non-uniform in-plane scale turns circles into ellipses — a circular-arc Seg can't represent
    # that, so bail (facet) when the profile has arcs and the in-plane scale is anisotropic.
    sx, sy = np.linalg.norm(R @ xd), np.linalg.norm(R @ yd)
    anisotropic = abs(sx - sy) > 1e-6 * max(sx, sy, 1.0)
    if anisotropic and any(s.kind == "arc" for loop in [ext.outer, *ext.inners] for s in loop):
        return None

    def to2d(p2):
        q = R @ (float(p2[0]) * xd + float(p2[1]) * yd)  # W@(o+..) - W@o = R@(..)
        return (float(np.dot(q, x_hat)), float(np.dot(q, y_hat)))

    # A mirror turns the outline round, and add_extrusion takes the side the material is on from its direction.
    ex, ey = to2d((1.0, 0.0)), to2d((0.0, 1.0))
    mirrored = ex[0] * ey[1] - ex[1] * ey[0] < 0.0

    def tf_loop(segs):
        out = []
        for s in segs:
            mid = None if s.mid is None else to2d(s.mid)
            spline = s.spline
            if spline is not None:
                spline = replace(spline, control_points_list=[to2d(_xy(p)) for p in spline.control_points_list])
            out.append(Seg(s.kind, to2d(s.start), to2d(s.end), mid=mid, spline=spline))
        return _reverse(out) if mirrored else out

    new_origin = tuple((Wm @ np.array([o[0], o[1], o[2], 1.0]))[:3])
    return Extrusion(
        origin=new_origin,
        xdir=tuple(x_hat),
        normal=tuple(n_hat),
        depth=depth2,
        outer=tf_loop(ext.outer),
        inners=[tf_loop(loop) for loop in ext.inners],
        name=ext.name,
        color=ext.color,
    )


def extrusion_from_geometry(geom, *, name="obj", color=None, translate=(0.0, 0.0, 0.0)):
    """Build an :class:`Extrusion` from an adapy ``Geometry`` whose solid is a
    plain ``ExtrudedAreaSolid``. Returns None if the geometry is not a supported
    extrusion (tapered/swept/revolved, curved plate, etc.).

    ``translate`` is added to the placement origin -- used to apply the parent
    part's absolute location, matching the OCC ``to_stp`` path.
    """
    from ada.geom.solids import ExtrudedAreaSolid, ExtrudedAreaSolidTapered

    solid = getattr(geom, "geometry", None)
    if solid is None:
        solid = getattr(geom, "solid", None)
    if not isinstance(solid, ExtrudedAreaSolid) or isinstance(solid, ExtrudedAreaSolidTapered):
        return None

    if float(solid.extruded_direction[2]) <= 0.0:
        logger.warning("%s extrudes along non-positive local z; skipping", name)
        return None

    pos = solid.position
    origin = (
        float(pos.location[0]) + translate[0],
        float(pos.location[1]) + translate[1],
        float(pos.location[2]) + translate[2],
    )
    xdir = tuple(float(v) for v in pos.ref_direction)
    normal = tuple(float(v) for v in pos.axis)

    profile = solid.swept_area
    if not hasattr(profile, "outer_curve"):
        # Parametric profile (Rectangle/I/T from an IFC import) — convert to a
        # concrete outline first, same seam the tessellation backends use.
        from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

        try:
            profile = parametric_profile_to_arbitrary(profile)
        except NotImplementedError as e:
            logger.warning("%s: swept profile %s not convertible (%s); skipping", name, type(profile).__name__, e)
            return None
    outer = _curve_to_segs(profile.outer_curve, is_outer=True)
    if outer is None:
        return None
    inners = []
    for inner in getattr(profile, "inner_curves", []) or []:
        loop = _curve_to_segs(inner, is_outer=False)
        if loop is None:
            return None
        inners.append(loop)

    return Extrusion(
        origin=origin,
        xdir=xdir,
        normal=normal,
        depth=float(solid.depth),
        outer=outer,
        inners=inners,
        name=name or "obj",
        color=color,
    )


def _primitive_to_extrusion(geom, *, name="obj", color=None, translate=(0.0, 0.0, 0.0)):
    """Box / Cylinder primitives ARE extrusions (a rectangle / circle swept along
    the local axis by z_length / height); route them through the proven extrusion
    path so they emit as watertight solids. Returns None for other primitives
    (Cone is tapered, Sphere periodic — handled elsewhere / not yet)."""
    from ada.geom.solids import Box, Cylinder

    solid = getattr(geom, "geometry", None)
    if isinstance(solid, Box):
        x, y = float(solid.x_length), float(solid.y_length)
        outer = [
            Seg("line", (0.0, 0.0), (x, 0.0)),
            Seg("line", (x, 0.0), (x, y)),
            Seg("line", (x, y), (0.0, y)),
            Seg("line", (0.0, y), (0.0, 0.0)),
        ]
        depth = float(solid.z_length)
    elif isinstance(solid, Cylinder):
        outer = circle_loop((0.0, 0.0), float(solid.radius), ccw=True)
        depth = float(solid.height)
    else:
        return None

    pos = solid.position
    origin = (
        float(pos.location[0]) + translate[0],
        float(pos.location[1]) + translate[1],
        float(pos.location[2]) + translate[2],
    )
    return Extrusion(
        origin=origin,
        xdir=tuple(float(v) for v in (pos.ref_direction if pos.ref_direction is not None else (1.0, 0.0, 0.0))),
        normal=tuple(float(v) for v in (pos.axis if pos.axis is not None else (0.0, 0.0, 1.0))),
        depth=depth,
        outer=outer,
        inners=[],
        name=name or "obj",
        color=color,
    )


def _units_to_step(part):
    return step_length_unit(getattr(part, "units", "m"))


def step_length_unit(units):
    """The STEP length unit and prefix of an adapy length unit."""
    units = str(getattr(units, "value", units)).lower()
    if units in ("mm", "millimetre", "millimeter") or units.endswith("mm"):
        return "METRE", "MILLI"
    return "METRE", None


def _part_fuses_from_fem(p) -> bool:
    """True for a part whose Beam/Plate haven't been materialised but whose FEM
    mesh carries elements — stream its objects straight from the mesh."""
    fem = getattr(p, "fem", None)
    return fem is not None and (len(p.plates) + len(p.beams)) == 0 and len(fem.elements) > 0


# Merge strategies that emit ANALYTIC surfaces (one CYLINDRICAL_SURFACE per tube
# member etc.) instead of folding shells into flat plates — see iter_fem_analytic_faces.
_ANALYTIC_STRATEGIES = {"cylinder", "analytic"}


class _AnalyticShell:
    """A lightweight physical-object shim carrying a whole FEM's analytic face shell
    (recognised cylinders + flat facets), so the streaming emit loop's B-rep path
    (``add_brep``) writes it like any other object."""

    def __init__(self, shell, name):
        self._shell = shell
        self.name = name
        self.color = None
        self.parent = None

    def solid_geom(self):
        from ada.geom import Geometry

        return Geometry(id=self.name, geometry=self._shell, color=None, transforms=None)


def _iter_stream_objects(part, merge_strategy=None):
    """Yield physical objects to stream, fusing Beam/Plate straight from the FEM
    mesh (``Part.iter_objects_from_fem``, one at a time, detached) when they
    haven't been materialised — so the whole concept set is never resident (the
    same win as the IFC streaming writer). Built objects (CAD shapes, pipes, or
    already-materialised beams/plates) come from the part as before.

    ``merge_strategy`` folds shells into plates via the shared object-free face
    engine (passed straight to ``iter_objects_from_fem``); the analytic strategies
    (``cylinder``) instead emit one recognised-surface shell for the whole FEM."""
    from ada import Beam, Plate

    if merge_strategy and str(merge_strategy).lower() in _ANALYTIC_STRATEGIES:
        # One analytic shell for ALL fem under `part` (cylinders + flat trim facets);
        # then any built objects that aren't fused Beam/Plate.
        from ada.fem.formats.mesh_faces import iter_fem_analytic_faces
        from ada.geom.surfaces import OpenShell, ShellBasedSurfaceModel

        faces = list(iter_fem_analytic_faces(part))
        if faces:
            shell = ShellBasedSurfaceModel(sbsm_boundary=[OpenShell(cfs_faces=faces)])
            yield _AnalyticShell(shell, f"{part.name or 'model'}_analytic")
        for p in part.get_all_parts_in_assembly(include_self=True):
            fused = _part_fuses_from_fem(p)
            if fused:
                # The analytic face engine covers SHELL elements only — LINE (beam) elements have
                # no shell faces and were silently dropped here (a beam+plate FEM exported to STEP
                # with the plate alone; parity flagged the bbox loss). Fuse beams the same way the
                # non-analytic branch does; plates stay with the analytic shell above.
                yield from p.iter_objects_from_fem(beams=True, plates=False, detached=True)
            for o in p.get_all_physical_objects(sub_elements_only=True, pipe_to_segments=True):
                if not fused or not isinstance(o, (Beam, Plate)):
                    yield o
        return

    for p in part.get_all_parts_in_assembly(include_self=True):
        if _part_fuses_from_fem(p):
            yield from p.iter_objects_from_fem(beams=True, plates=True, detached=True, merge_strategy=merge_strategy)
            for o in p.get_all_physical_objects(sub_elements_only=True, pipe_to_segments=True):
                if not isinstance(o, (Beam, Plate)):  # shapes / pipes / masses still need emitting
                    yield o
        else:
            yield from p.get_all_physical_objects(sub_elements_only=True, pipe_to_segments=True)


def _estimate_object_count(part) -> int:
    n = 0
    for p in part.get_all_parts_in_assembly(include_self=True):
        if _part_fuses_from_fem(p):
            n += len(p.fem.elements)  # rough: shells→plates, lines→beams
        else:
            n += sum(1 for _ in p.get_all_physical_objects(sub_elements_only=True, pipe_to_segments=True))
    return n


def write_step_stream(
    part,
    destination_file,
    *,
    schema="AP242",
    assembly=True,
    progress_callback=None,
    fuse_fem=True,
    merge_strategy=None,
    log_summary=True,
):
    """Stream every supported physical object under ``part`` to a STEP file.

    Returns the stats of :meth:`StreamTally.stats`: ``{"emitted": int, "skipped": int}``, and
    what was skipped or faceted when anything was. Kernel-free --
    builds no OCC/adacpp shapes, so it avoids the memory spike that OOMs the OCC
    ``STEPCAFControl_Writer`` path on large FEM models.

    ``fuse_fem`` (default) streams Beam/Plate straight from a part's FEM mesh when
    they haven't been materialised, so neither the concept objects nor the STEP
    entities are ever held whole — bounded memory. Set ``False`` to emit only the
    already-built objects (e.g. an explicit ``fem_to_objects=False`` job).

    ``merge_strategy`` folds shells into plates via the shared object-free face
    engine before emit (same source the IFC and Genie-XML streamers use).
    """
    if fuse_fem:
        objects = _iter_stream_objects(part, merge_strategy=merge_strategy)
    else:
        objects = part.get_all_physical_objects(pipe_to_segments=True)
    total = _estimate_object_count(part)
    lu, lp = _units_to_step(part)
    tally = StreamTally()

    dest = pathlib.Path(destination_file)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w") as fh:
        writer = Ap242StreamWriter(
            fh,
            schema=schema,
            length_unit=lu,
            length_prefix=lp,
            product_name=part.name or "model",
            assembly=assembly,
        )
        writer.begin()
        for i, obj in enumerate(objects, start=1):
            surface_models = writer.surface_models
            tally.add(obj, *write_stream_object(writer, obj, part))
            if writer.surface_models > surface_models:
                tally.shells.append(getattr(obj, "name", None) or type(obj).__name__)
            if progress_callback is not None:
                progress_callback(i, max(total, i))
        writer.end()

    stats = tally.stats()
    if log_summary:
        tally.log()
        logger.info("write_step_stream: emitted %d, skipped %d of %d", stats["emitted"], stats["skipped"], total)
    return stats


#: Object names a warning spells out before it says how many more there are.
_NAMES_IN_WARNING = 20


def name_list(names) -> str:
    """``names`` for a log line, cut after ``_NAMES_IN_WARNING`` of them."""
    names = [str(n) for n in names]
    more = len(names) - _NAMES_IN_WARNING
    return ", ".join(names[:_NAMES_IN_WARNING]) + (f" and {more} more" if more > 0 else "")


@dataclass
class StreamTally:
    """What became of the objects of one STEP file: written, written as facets, or left out and why."""

    emitted: int = 0
    skipped: dict = field(default_factory=dict)  # reason -> names
    faceted: list = field(default_factory=list)
    shells: list = field(default_factory=list)

    def add(self, obj, done: bool, faceted: bool = False, reason: str | None = None) -> None:
        name = getattr(obj, "name", None) or type(obj).__name__
        if done:
            self.emitted += 1
            if faceted:
                self.faceted.append(name)
        else:
            self.skipped.setdefault(reason or "unsupported geometry", []).append(name)

    def stats(self) -> dict:
        """``{"emitted", "skipped"}``, and only when there is something to say: ``"faceted"`` (how many of the
        emitted solids are facets where the source is not), ``"shells"`` (how many of the emitted objects are
        faces that bound no solid), ``"reasons"`` (reason -> count of the skipped) and the names of each."""
        out = {"emitted": self.emitted, "skipped": sum(len(v) for v in self.skipped.values())}
        if self.skipped:
            out["reasons"] = {reason: len(names) for reason, names in self.skipped.items()}
            out["skipped_names"] = [n for names in self.skipped.values() for n in names]
        if self.faceted:
            out["faceted"] = len(self.faceted)
            out["faceted_names"] = list(self.faceted)
        if self.shells:
            out["shells"] = len(self.shells)
            out["shell_names"] = list(self.shells)
        return out

    def log(self) -> None:
        for reason, names in self.skipped.items():
            logger.warning("STEP: %d object(s) left out, %s: %s", len(names), reason, name_list(names))
        if self.faceted:
            logger.warning("STEP: %d solid(s) written as facets: %s", len(self.faceted), name_list(self.faceted))
        if self.shells:
            logger.info("STEP: %d object(s) written as shells: %s", len(self.shells), name_list(self.shells))


def write_stream_object(writer: Ap242StreamWriter, obj, root) -> tuple[bool, bool, str | None]:
    """Write one physical object: ``(written, written as facets, why not)``."""
    from ada.api.plates import PlateCurved

    if isinstance(obj, PlateCurved) and obj.has_own_body:
        return False, False, "curved plate has backend body"

    geom, name, color, world = _object_geom_meta(obj)
    if geom is None:
        return False, False, "no solid geometry"
    faceted_before = writer.faceted_solids
    writer.refusal = None

    def outcome(done: bool):
        why = None if done else f"no STEP form for {_kind(geom)}" + (f": {writer.refusal}" if writer.refusal else "")
        return done, writer.faceted_solids > faceted_before, why

    # Assembly breadcrumb (owning Part chain up to the root) so each
    # streamed object lands under its real part, not flat under the root.
    parent_path = _object_parent_path(obj, root)
    # transforms ride obj.geom (the mapped-item mesh-level instances); solid_geom()
    # strips them. World order (matching the tessellation path + the ifcopenshell oracle)
    # is world placement @ transform[k] @ local — so bake the LOCAL geometry
    # (obj.geom.geometry, pre-placement) under self._tf = W @ transform[k].
    obj_geom = getattr(obj, "geom", None)
    transforms = getattr(obj_geom, "transforms", None) if obj_geom is not None else None
    if transforms:
        # Mapped / instanced shape: N world 4x4s from a multi-instance IfcMappedItem. The
        # analytic writers place a single solid (dropping N-1 instances). Emit ONE solid
        # per instance, ANALYTICALLY where possible — transform the Extrusion (exact
        # planar faces + line/arc edges preserved, no tessellation) and emit via
        # add_extrusion. Only a transform the analytic form can't carry (oblique/elliptic
        # under shear) falls back to a faceted bake — facet-but-present, never dropped.
        import numpy as np

        from ada.geom import Geometry

        P = np.eye(4) if world is None else world
        solids, why_not = _exact_solids(obj_geom)
        if why_not is not None:
            return False, False, why_not
        if solids is not None:
            placed = [
                _write_exact_solids(writer, solids, P @ np.asarray(m, dtype=float), name, color, parent_path)
                for m in transforms
            ]
            if any(placed) and not all(placed):
                left = f"{placed.count(False)} of its {len(placed)} instances have no STEP form: {writer.refusal}"
                return False, writer.faceted_solids > faceted_before, left
            return outcome(all(placed))
        base_ext = extrusion_from_geometry(Geometry(name, obj_geom.geometry), name=name, color=color)
        n_ok = 0
        for m in transforms:
            W = P @ np.asarray(m, dtype=float)
            placed = _transform_extrusion(base_ext, W) if base_ext is not None else None
            if placed is not None:
                writer.add_extrusion(placed, parent_path=parent_path)
                n_ok += 1
            elif (
                writer.add_baked_instances(
                    obj_geom.geometry,
                    name=name,
                    color=color,
                    transforms=[tuple(W.ravel())],
                    parent_path=parent_path,
                )
                > 0
            ):
                n_ok += 1
        return outcome(n_ok > 0)

    solids, why_not = _exact_solids(geom)
    if why_not is not None:
        return False, False, why_not
    if solids is not None:
        return outcome(_write_exact_solids(writer, solids, world, name, color, parent_path))

    # The geometry is local to the object: place it in the world by its absolute placement
    ext = extrusion_from_geometry(geom, name=name, color=color) or _primitive_to_extrusion(geom, name=name, color=color)
    placed = ext if ext is None or world is None else _transform_extrusion(ext, world)
    transform = None if world is None else tuple(float(x) for x in world.ravel())
    if placed is not None:
        writer.add_extrusion(placed, parent_path=parent_path)
        return outcome(True)
    if ext is not None and (
        writer.add_baked_instances(
            geom.geometry, name=name, color=color, transforms=[transform], parent_path=parent_path
        )
        > 0
    ):
        return outcome(True)
    # B-rep fallback: imported shapes, pure shells, analytic faces
    from .cut_solids import SHELLS

    g, voids = geom.geometry, []
    if isinstance(g, SHELLS):
        g, voids = _classify_shell(g, obj, name)
        writer.closed_edge_flags = True  # what a reader made of a solid has them as the file states them
    try:
        item = writer.add_brep(g, name=name, color=color, transform=transform, parent_path=parent_path, voids=voids)
    finally:
        writer.closed_edge_flags = False
    return outcome(item is not None)


def _is_topologically_open(cfs) -> bool:
    """Whether a bare ``ConnectedFaceSet`` has free boundary edges (or no faces / non-periodic
    boundless faces), indicating an open surface shell."""
    from collections import Counter

    from ada.cadit.ngeom.deserialize import _edge_keys

    faces = getattr(cfs, "cfs_faces", None) or []
    if not faces:
        return True
    edge_use = Counter(key for f in faces for key in _edge_keys(f))
    if not edge_use:
        import ada.geom.surfaces as su

        return not any(isinstance(f.face_surface, (su.SphericalSurface, su.ToroidalSurface)) for f in faces)
    return any(n % 2 == 1 for n in edge_use.values())


def _classify_shell(g, obj, name):
    """Classify a ``ClosedShell`` or ``ConnectedFaceSet`` before B-rep emission.

    When a CAD backend is available, validates that the faces bound a valid solid via
    ``cut_solids.shell_solid``:
    - Open shells (free boundary edges) become ``OpenShell`` (``OPEN_SHELL`` surface model).
    - Topologically closed shells that fail solid validation (e.g. self-intersecting shells)
      become ``ShellBasedSurfaceModel([ClosedShell(...)])`` with a warning.
    - Valid solids proceed through ``solids_of`` to separate outer shell and cavities.

    When no CAD backend is installed, falls back to the topological open-shell check.
    """
    import ada.geom.surfaces as su
    from ada.api.plates import PlateCurved

    from . import cut_solids
    from .solid_shells import solids_of

    is_open = type(g) is su.ConnectedFaceSet and _is_topologically_open(g)
    try:
        from ada.cad import active_backend

        backend = active_backend()
    except Exception:  # noqa: BLE001 - no CAD backend installed; trust the topological check
        backend = None

    if backend is not None:
        if isinstance(obj, PlateCurved):
            solid = cut_solids.shell_solid(g, backend, True, True)
        else:
            solid = cut_solids.shell_solid(g, backend)
        if solid is None:
            if is_open:
                return su.OpenShell(cfs_faces=g.cfs_faces), []
            logger.warning("STEP: %r is written as a shell: its faces close, but bound no valid solid", name)
            closed = g if isinstance(g, su.ClosedShell) else su.ClosedShell(cfs_faces=g.cfs_faces)
            return su.ShellBasedSurfaceModel([closed]), []
    elif is_open:
        return su.OpenShell(cfs_faces=g.cfs_faces), []

    ((outer, voids),), _ = solids_of(g)
    return outer, voids


def _exact_solids(geom) -> tuple[list | None, str | None]:
    """What to write for a swept solid or one with boolean operations, as geometries of its own frame, or why it
    cannot be written. ``(None, None)`` for any other geometry."""
    from ada.geom.sweep_brep import is_swept_solid

    from .cut_solids import CutNotEvaluated, cut_solid_to_shells, has_cuts

    if has_cuts(geom):
        try:
            return cut_solid_to_shells(geom), None
        except CutNotEvaluated as exc:
            return None, str(exc)
    return ([geom.geometry], None) if is_swept_solid(geom.geometry) else (None, None)


def _write_exact_solids(writer, solids, matrix, name, color, parent_path) -> bool:
    """Write each of ``solids`` placed by the 4x4 ``matrix`` (None for the identity)."""
    transform = None
    if matrix is not None:
        placed = _similarity(matrix)
        if placed is None:
            return _write_sheared_solids(writer, solids, matrix, name, color, parent_path)
        scale, transform = placed
        if scale != 1.0:
            from ada.geom import Geometry
            from ada.geom.scaling import scale_geometry

            solids = [scale_geometry(Geometry(name, g), scale).geometry for g in solids]
    writer.closed_edge_flags = True
    try:
        items = [
            writer.add_brep(g, name=name, color=color, transform=transform, parent_path=parent_path) for g in solids
        ]
    finally:
        writer.closed_edge_flags = False
    return all(item is not None for item in items)


def _similarity(matrix) -> tuple[float, tuple] | None:
    """As ``rigid_and_scale``, but a mirrored placement has the reflection in its rigid part."""
    import numpy as np

    from ada.geom.scaling import rigid_and_scale

    placed = rigid_and_scale(matrix)
    if placed is not None:
        return placed
    flip = np.diag([-1.0, 1.0, 1.0, 1.0])
    placed = rigid_and_scale(np.asarray(matrix, dtype=float) @ flip)
    if placed is None:
        return None
    scale, rigid = placed
    return scale, tuple(float(x) for x in (np.reshape(rigid, (4, 4)) @ flip).ravel())


def _write_sheared_solids(writer, solids, matrix, name, color, parent_path) -> bool:
    """A stretched or sheared solid: its circles and planes need another form, so it goes as facets."""
    if not all(_may_be_faceted(g) for g in solids):
        writer.refusal = "a placement that stretches or shears it"
        return False
    transforms = [tuple(float(x) for x in matrix.ravel())]
    return all(
        writer.add_baked_instances(g, name=name, color=color, transforms=transforms, parent_path=parent_path)
        for g in solids
    )


def _may_be_faceted(g) -> bool:
    """Whether the mesher gives a usable solid for a sweep that has no smooth form. Not for a hollow profile: it
    meshes that as one closed solid inside another, so the void would add to the volume instead of leaving it."""
    import ada.geom.solids as so

    return isinstance(g, so.FixedReferenceSweptAreaSolid) and not getattr(g.swept_area, "inner_curves", None)


def _kind(geom) -> str:
    return type(getattr(geom, "geometry", geom)).__name__


def _axis_or(d, default):
    """A direction as a 3-list, or ``default`` when the optional axis is unset."""
    return list(d) if d is not None else list(default)


def _edge_curve_value_sig(g):
    """A value signature of an edge's underlying curve (see _brep_oriented's key).
    Mirrors ada.cadit.ngeom.deserialize._edge_curve_sig, duplicated here so the
    streaming writer stays numpy-free for the slim worker."""
    if g is None:
        return None
    tname = type(g).__name__
    pos = getattr(g, "position", None)
    loc = tuple(float(v) for v in pos.location) if pos is not None else None
    if hasattr(g, "radius"):
        return (tname, loc, float(g.radius))
    if hasattr(g, "semi_axis1"):
        return (tname, loc, float(g.semi_axis1), float(g.semi_axis2))
    cps = getattr(g, "control_points_list", None)
    if cps is not None:
        return (tname, tuple(tuple(float(v) for v in p) for p in cps))
    return (tname, loc)


def _half_turn_axis(ec, g):
    """The axis of a circular edge that is half a turn, rounded; None for any other edge. Two ends and a centre fix
    the plane of an arc unless the three lie on one line: the meridians between a sphere's poles are many edges with
    the same ends, centre and radius."""
    if type(g).__name__ not in ("Circle", "Ellipse"):
        return None
    pos = g.position
    size = float(g.radius) if hasattr(g, "radius") else float(g.semi_axis1)
    if any(abs(float(a) + float(b) - 2.0 * float(c)) > 1e-7 * size for a, b, c in zip(ec.start, ec.end, pos.location)):
        return None
    return tuple(round(float(c), 6) + 0.0 for c in _axis_or(pos.axis, (0, 0, 1)))


def _object_parent_path(obj, root):
    """Root-first ``(rep_id, name)`` breadcrumb of an object's owning Part chain,
    up to but excluding the ``root`` product (which the writer emits as the assembly
    root). ``None`` when the object sits directly under the root. ``rep_id`` is the
    Part's ``id()`` — a stable key for the duration of one streamed write, enough for
    ``_register_asm_path`` to rebuild the nested PRODUCT / NAUO tree. Names are left
    unescaped; ``_register_asm_path`` escapes them."""
    levels: list = []
    node = getattr(obj, "parent", None)
    while node is not None and node is not root:
        rep_id = id(node)
        name = getattr(node, "name", None) or f"asm_{rep_id}"
        levels.append((rep_id, name))
        node = getattr(node, "parent", None)
    levels.reverse()
    return levels or None


def _linear_to_srgb(c: float) -> float:
    """Linear RGB [0, 1] -> sRGB [0, 1] (IEC 61966-2-1), matching STEP COLOUR_RGB."""
    if c <= 0.0:
        return 0.0
    if c >= 1.0:
        return 1.0
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055


def _object_geom_meta(obj):
    """(geom, name, color, world) for a physical object, or (None, ...) if it has no usable solid geometry. ``geom``
    is local to the object and ``world`` its 4x4 placement in the world (None for the identity). Shared by the
    extrusion and B-rep emit paths."""
    none = (None, None, None, None)
    solid_geom = getattr(obj, "solid_geom", None)
    if solid_geom is None:
        return none
    try:
        geom = solid_geom()
    except Exception as exc:  # degenerate geometry, unsupported type, etc.
        logger.warning("solid_geom() failed for %s (%s); skipping", getattr(obj, "name", "?"), exc)
        return none

    world_matrix = getattr(obj, "world_matrix", None)
    world = world_matrix() if world_matrix is not None else None

    color = None
    obj_color = getattr(obj, "color", None)
    if obj_color is not None and getattr(obj_color, "rgb", None) is not None:
        try:
            # ada stores linear RGB while STEP COLOUR_RGB carries sRGB (matching the B-rep writer).
            # Convert here rather than in _emit_color so STEP->STEP keeps source file numbers unchanged.
            color = tuple(_linear_to_srgb(float(c)) for c in obj_color.rgb)
        except Exception:
            color = None

    return geom, getattr(obj, "name", "obj"), color, world


def _extrusion_from_object(obj):
    """Best-effort Extrusion for a single physical object in world coordinates, or None."""
    geom, name, color, world = _object_geom_meta(obj)
    if geom is None:
        return None
    ext = extrusion_from_geometry(geom, name=name, color=color)
    if ext is None or world is None:
        return ext
    return _transform_extrusion(ext, world)
