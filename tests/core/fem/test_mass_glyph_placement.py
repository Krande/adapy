"""Regression: the FEM-concepts mass *overlay* glyph must sit exactly where the mass *geometry*
is rendered. build_mass_glyphs used the raw MassPoint cog while the sphere renders at its local cog
moved to the world by the placement, so any mass with a non-identity placement (e.g. a model
pipeline positions equipment via placement) drew the amber overlay offset from the actual mass point.
"""

from ada import Part, Placement
from ada.api.mass import MassPoint
from ada.api.transforms import to_global_points
from ada.extension.fem_concepts_builder import build_mass_glyphs


def _coords(v):
    # MassGlyph.position is a pydantic Vec3 (RootModel); geometry.center is a Point. Normalise
    # both to a plain list of floats.
    root = getattr(v, "root", v)
    return [float(x) for x in root]


def _approx(a, b, tol=1e-9):
    a, b = _coords(a), _coords(b)
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


def _sphere_center(mp: MassPoint):
    """Where the sphere renders: its local center moved to the world by the placement"""
    return _coords(to_global_points(mp, mp.solid_geom().geometry.center))


def test_mass_glyph_matches_geometry_identity_placement():
    p = Part("P")
    p._masses.append(MassPoint("m", (1.0, 2.0, 3.0), 50.0))

    (glyph,) = build_mass_glyphs(p)
    assert _approx(glyph.position, _sphere_center(p.masses[0]))
    assert _approx(glyph.position, [1.0, 2.0, 3.0])


def test_mass_glyph_matches_geometry_translated_placement():
    p = Part("P")
    p._masses.append(MassPoint("m", (1.0, 2.0, 3.0), 50.0, placement=Placement(origin=(10.0, 20.0, 30.0))))

    (glyph,) = build_mass_glyphs(p)
    # Overlay must land on the rendered sphere, i.e. cog shifted by the placement origin —
    # NOT the raw cog (the bug).
    assert _approx(glyph.position, _sphere_center(p.masses[0]))
    assert _approx(glyph.position, [11.0, 22.0, 33.0])
    assert not _approx(glyph.position, [1.0, 2.0, 3.0])


def test_mass_glyph_kind_from_metadata():
    """A producer tags a MassPoint's intent in metadata["mass_kind"]; build_mass_glyphs carries it
    onto the glyph as-is so the viewer's mass overlay can split equipment/design/point buckets."""
    p = Part("P")
    equipment = MassPoint("equipment-mass", (0.0, 0.0, 0.0), 1000.0)
    equipment.metadata["mass_kind"] = "equipment"
    design = MassPoint("design-mass", (1.0, 0.0, 0.0), 500.0)
    design.metadata["mass_kind"] = "design"
    plain = MassPoint("plain-mass", (2.0, 0.0, 0.0), 10.0)
    p._masses.extend([equipment, design, plain])

    glyphs = {g.name: g for g in build_mass_glyphs(p)}
    # MassGlyph.kind is the generated Kind enum (fem_concepts_schema.py); .value is what actually
    # reaches the GLB (FemConcepts.model_dump(mode="json") serialises an Enum to its value, same
    # as a plain string would).
    assert glyphs["equipment-mass"].kind.value == "equipment"
    assert glyphs["design-mass"].kind.value == "design"
    assert glyphs["plain-mass"].kind is None  # no mass_kind set -> plain point mass


def test_mass_glyph_kind_ignores_unknown_value():
    """A metadata value outside the three known kinds is dropped, not forwarded as-is -- the glyph
    schema only knows equipment/design/point, and a bogus value must fall back to "no kind" rather
    than fail the whole GLB export."""
    p = Part("P")
    m = MassPoint("odd", (0.0, 0.0, 0.0), 1.0)
    m.metadata["mass_kind"] = "not-a-real-kind"
    p._masses.append(m)

    (glyph,) = build_mass_glyphs(p)
    assert glyph.kind is None
