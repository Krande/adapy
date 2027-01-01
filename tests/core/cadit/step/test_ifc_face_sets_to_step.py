"""IFC tessellated face sets (IfcTriangulatedFaceSet, IfcPolygonalFaceSet) to STEP.

Synthetic IFC4 files for every case, checked through both routes (from_ifc -> to_stp on each
installed CAD backend, and the server converter _via_ifc_to_step) with STEP read-back verifying
solid count, volume, and placement."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.guid
import pytest

import ada
from ada.cadit.step.ifc_to_step_check import same_colour
from ada.comms.rest.converters.step_stream import _via_ifc_to_step
from ada.fem.formats import conversion_report

RED = (0.9, 0.1, 0.1)
BLUE = (0.1, 0.2, 0.9)


def _box_coords(dx=1.0, dy=2.0, dz=3.0, origin=(0.0, 0.0, 0.0)):
    ox, oy, oz = origin
    return [
        (ox, oy, oz),
        (ox + dx, oy, oz),
        (ox + dx, oy + dy, oz),
        (ox, oy + dy, oz),
        (ox, oy, oz + dz),
        (ox + dx, oy, oz + dz),
        (ox + dx, oy + dy, oz + dz),
        (ox, oy + dy, oz + dz),
    ]


_BOX_QUADS = [
    (1, 4, 3, 2),
    (5, 6, 7, 8),
    (1, 2, 6, 5),
    (2, 3, 7, 6),
    (3, 4, 8, 7),
    (4, 1, 5, 8),
]

_BOX_TRIS = [(q[0], q[1], q[2]) for q in _BOX_QUADS] + [(q[0], q[2], q[3]) for q in _BOX_QUADS]


def _base_ifc(precision=1e-5):
    f = ifcopenshell.file(schema="IFC4")
    origin = f.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0))
    axes = f.create_entity("IfcAxis2Placement3D", origin)
    ctx = f.create_entity("IfcGeometricRepresentationContext", None, "Model", 3, precision, axes, None)
    unit = f.create_entity("IfcSIUnit", None, "LENGTHUNIT", None, "METRE")
    units = f.create_entity("IfcUnitAssignment", [unit])
    project = f.create_entity(
        "IfcProject", GlobalId=ifcopenshell.guid.new(), Name="P", RepresentationContexts=[ctx], UnitsInContext=units
    )
    site = f.create_entity("IfcSite", GlobalId=ifcopenshell.guid.new(), Name="S")
    f.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=project, RelatedObjects=[site])
    return f, ctx, axes, site


def _attach_product(f, ctx, site, item, name="Block", place=(0.0, 0.0, 0.0)):
    rep = f.create_entity("IfcShapeRepresentation", ctx, "Body", "Tessellation", [item])
    pds = f.create_entity("IfcProductDefinitionShape", None, None, [rep])
    lp = f.create_entity(
        "IfcLocalPlacement",
        None,
        f.create_entity("IfcAxis2Placement3D", f.create_entity("IfcCartesianPoint", tuple(float(v) for v in place))),
    )
    prod = f.create_entity(
        "IfcBuildingElementProxy", GlobalId=ifcopenshell.guid.new(), Name=name, ObjectPlacement=lp, Representation=pds
    )
    f.create_entity(
        "IfcRelContainedInSpatialStructure",
        GlobalId=ifcopenshell.guid.new(),
        RelatedElements=[prod],
        RelatingStructure=site,
    )
    return prod


def _make_tfs(f, coords, tris, closed=True):
    pt_list = f.create_entity("IfcCartesianPointList3D", coords)
    return f.create_entity("IfcTriangulatedFaceSet", Coordinates=pt_list, Closed=closed, CoordIndex=tris)


def _make_pfs(f, coords, quads, closed=True, holes=None):
    pt_list = f.create_entity("IfcCartesianPointList3D", coords)
    holes = holes or {}
    faces = []
    for i, q in enumerate(quads):
        if i in holes:
            faces.append(f.create_entity("IfcIndexedPolygonalFaceWithVoids", list(q), [list(h) for h in holes[i]]))
        else:
            faces.append(f.create_entity("IfcIndexedPolygonalFace", list(q)))
    return f.create_entity("IfcPolygonalFaceSet", Coordinates=pt_list, Closed=closed, Faces=faces)


def _read_step_metrics(step_path, backend):
    read = backend.read_step_shapes(step_path.read_bytes(), "M")
    # A compound of several solids is listed as itself and once more for each solid in it
    read = [rec for rec in read if len(backend.solids(rec.shape)) > 1] or read
    solids = []
    shells = []
    colours = []
    for rec in read:
        s_list = backend.solids(rec.shape)
        if s_list:
            solids.extend(s_list)
        elif backend.faces(rec.shape):
            shells.append(rec.shape)
        if getattr(rec, "color", None) is not None:
            colours.append(tuple(rec.color)[:3])
    return solids, shells, colours


def _noop_progress(_stage, _frac):
    pass


@pytest.mark.parametrize("kind", ["tfs", "pfs"])
def test_closed_block_1x2x3_both_routes(tmp_path, pinned_backend, kind):
    f, ctx, _axes, site = _base_ifc()
    coords = _box_coords(1.0, 2.0, 3.0)
    item = _make_tfs(f, coords, _BOX_TRIS, closed=True) if kind == "tfs" else _make_pfs(f, coords, _BOX_QUADS, True)
    _attach_product(f, ctx, site, item, name=f"block_{kind}", place=(5.0, 2.0, 1.0))
    ifc_path = tmp_path / f"{kind}.ifc"
    f.write(str(ifc_path))

    # Route 1: from_ifc -> to_stp
    stp_ada = tmp_path / f"{kind}_ada.stp"
    ada.from_ifc(ifc_path).to_stp(stp_ada)
    solids, _shells, _ = _read_step_metrics(stp_ada, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(6.0, rel=1e-5)
    com = pinned_backend.center_of_mass(solids[0])
    assert (com.x, com.y, com.z) == pytest.approx((5.5, 3.0, 2.5), abs=1e-4)

    # Route 2: server _via_ifc_to_step
    stp_srv = _via_ifc_to_step(ifc_path, _noop_progress)
    solids_s, _, _ = _read_step_metrics(stp_srv, pinned_backend)
    assert len(solids_s) == 1
    assert pinned_backend.volume(solids_s[0]) == pytest.approx(6.0, rel=1e-5)
    com_s = pinned_backend.center_of_mass(solids_s[0])
    assert (com_s.x, com_s.y, com_s.z) == pytest.approx((5.5, 3.0, 2.5), abs=1e-4)


def test_polygonal_face_with_hole_both_routes(tmp_path, pinned_backend):
    f, ctx, _axes, site = _base_ifc()
    outer = _box_coords(2.0, 2.0, 2.0, origin=(0.0, 0.0, 0.0))
    inner = _box_coords(1.0, 1.0, 2.0, origin=(0.5, 0.5, 0.0))
    faces = list(_BOX_QUADS) + [
        (9, 13, 14, 10),
        (10, 14, 15, 11),
        (11, 15, 16, 12),
        (12, 16, 13, 9),
    ]
    holes = {0: [(9, 10, 11, 12)], 1: [(13, 16, 15, 14)]}
    item = _make_pfs(f, outer + inner, faces, closed=True, holes=holes)
    _attach_product(f, ctx, site, item, name="holed_block")
    ifc_path = tmp_path / "holed.ifc"
    f.write(str(ifc_path))

    stp_ada = tmp_path / "holed_ada.stp"
    ada.from_ifc(ifc_path).to_stp(stp_ada)
    solids, _, _ = _read_step_metrics(stp_ada, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(6.0, rel=1e-5)

    stp_srv = _via_ifc_to_step(ifc_path, _noop_progress)
    solids_s, _, _ = _read_step_metrics(stp_srv, pinned_backend)
    assert len(solids_s) == 1
    assert pinned_backend.volume(solids_s[0]) == pytest.approx(6.0, rel=1e-5)


def test_per_face_colour_map_keeps_dominant_colour_and_reports(tmp_path, pinned_backend):
    f, ctx, _axes, site = _base_ifc()
    item = _make_tfs(f, _box_coords(1.0, 2.0, 3.0), _BOX_TRIS, closed=True)
    colour_list = f.create_entity("IfcColourRgbList", [BLUE, RED])
    # 10 faces blue, 2 faces red -> dominant is BLUE
    f.create_entity(
        "IfcIndexedColourMap", MappedTo=item, Opacity=1.0, Colours=colour_list, ColourIndex=[1] * 10 + [2] * 2
    )
    _attach_product(f, ctx, site, item, name="coloured_block")
    ifc_path = tmp_path / "coloured.ifc"
    f.write(str(ifc_path))

    with conversion_report.collect() as report:
        stp_srv = _via_ifc_to_step(ifc_path, _noop_progress)
    solids, _, colours = _read_step_metrics(stp_srv, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(6.0, rel=1e-5)
    assert any(same_colour(c, BLUE) for c in colours), colours
    assert any(finding.keyword == "face colours" for finding in report.findings)


def test_textured_instanceless_type_product_converts_and_reports_texture(tmp_path, pinned_backend):
    f, ctx, axes, _site = _base_ifc()
    item = _make_tfs(f, _box_coords(1.0, 2.0, 3.0), _BOX_TRIS, closed=True)
    tex = f.create_entity("IfcImageTexture", True, True, "DIFFUSE", None, None, "sample.png")
    tlist = f.create_entity("IfcTextureVertexList", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)])
    f.create_entity("IfcIndexedTriangleTextureMap", [tex], item, tlist, [(1, 2, 3)] * len(_BOX_TRIS))
    rep = f.create_entity("IfcShapeRepresentation", ctx, "Body", "Tessellation", [item])
    rmap = f.create_entity("IfcRepresentationMap", axes, rep)
    f.create_entity("IfcBoilerType", GlobalId=ifcopenshell.guid.new(), Name="TexturedType", RepresentationMaps=[rmap])
    ifc_path = tmp_path / "textured_type.ifc"
    f.write(str(ifc_path))

    with conversion_report.collect() as report:
        stp_srv = _via_ifc_to_step(ifc_path, _noop_progress)
    solids, _, _ = _read_step_metrics(stp_srv, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(6.0, rel=1e-5)
    assert any(finding.keyword == "textures" for finding in report.findings)


@pytest.mark.parametrize("closed_flag", [False, None])
def test_open_or_unstated_face_set_stays_surface(tmp_path, pinned_backend, closed_flag):
    f, ctx, _axes, site = _base_ifc()
    item = _make_tfs(f, _box_coords(1.0, 2.0, 3.0), _BOX_TRIS, closed=closed_flag)
    _attach_product(f, ctx, site, item, name="open_tfs")
    ifc_path = tmp_path / f"open_{closed_flag}.ifc"
    f.write(str(ifc_path))

    stp_ada = tmp_path / f"open_{closed_flag}_ada.stp"
    ada.from_ifc(ifc_path).to_stp(stp_ada)
    solids, shells, _ = _read_step_metrics(stp_ada, pinned_backend)
    assert len(solids) == 0
    assert len(shells) >= 1


def test_closed_with_gap_stays_open_and_reported(tmp_path, pinned_backend):
    f, ctx, _axes, site = _base_ifc()
    item = _make_tfs(f, _box_coords(1.0, 2.0, 3.0), _BOX_TRIS[:-1], closed=True)
    _attach_product(f, ctx, site, item, name="gapped")
    ifc_path = tmp_path / "gapped.ifc"
    f.write(str(ifc_path))

    with conversion_report.collect() as report:
        stp_srv = _via_ifc_to_step(ifc_path, _noop_progress)
    solids, shells, _ = _read_step_metrics(stp_srv, pinned_backend)
    assert len(solids) == 0
    assert len(shells) >= 1
    assert any("declared closed, left as open surface" in finding.reason for finding in report.findings)


def test_flipped_winding_and_doubled_vertices_produce_positive_solid(tmp_path, pinned_backend):
    f, ctx, _axes, site = _base_ifc()
    base = _box_coords(1.0, 2.0, 3.0)
    dup_coords = []
    dup_tris = []
    for a, b, c in _BOX_TRIS:
        k = len(dup_coords)
        dup_coords.extend([base[a - 1], base[c - 1], base[b - 1]])  # flipped & doubled
        dup_tris.append((k + 1, k + 2, k + 3))
    item = _make_tfs(f, dup_coords, dup_tris, closed=True)
    _attach_product(f, ctx, site, item, name="flipped_dup")
    ifc_path = tmp_path / "flipped_dup.ifc"
    f.write(str(ifc_path))

    stp_ada = tmp_path / "flipped_dup.stp"
    ada.from_ifc(ifc_path).to_stp(stp_ada)
    solids, _, _ = _read_step_metrics(stp_ada, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(6.0, rel=1e-5)


def test_cavity_and_multiple_bodies_in_one_face_set(tmp_path, pinned_backend):
    # Cavity: 4x4x4 outer minus 2x2x2 inner -> 56 m3
    f, ctx, _axes, site = _base_ifc()
    coords = _box_coords(4.0, 4.0, 4.0) + _box_coords(2.0, 2.0, 2.0, origin=(1.0, 1.0, 1.0))
    quads = list(_BOX_QUADS) + [tuple(i + 8 for i in q) for q in _BOX_QUADS]
    _attach_product(f, ctx, site, _make_pfs(f, coords, quads, closed=True), name="hollow")
    ifc_cavity = tmp_path / "cavity.ifc"
    f.write(str(ifc_cavity))

    stp_cav = tmp_path / "cavity.stp"
    ada.from_ifc(ifc_cavity).to_stp(stp_cav)
    solids, _, _ = _read_step_metrics(stp_cav, pinned_backend)
    assert len(solids) == 1
    assert pinned_backend.volume(solids[0]) == pytest.approx(56.0, rel=1e-4)

    # Two separate 1x2x3 bodies in one face set -> 2 solids, 6 m3 each
    f2, ctx2, _axes2, site2 = _base_ifc()
    coords2 = _box_coords(1.0, 2.0, 3.0) + _box_coords(1.0, 2.0, 3.0, origin=(5.0, 0.0, 0.0))
    tris2 = list(_BOX_TRIS) + [tuple(i + 8 for i in t) for t in _BOX_TRIS]
    _attach_product(f2, ctx2, site2, _make_tfs(f2, coords2, tris2, closed=True), name="two_blocks")
    ifc_two = tmp_path / "two.ifc"
    f2.write(str(ifc_two))

    stp_two = tmp_path / "two.stp"
    ada.from_ifc(ifc_two).to_stp(stp_two)
    solids2, _, _ = _read_step_metrics(stp_two, pinned_backend)
    assert len(solids2) == 2
    assert sorted(pinned_backend.volume(s) for s in solids2) == pytest.approx([6.0, 6.0], rel=1e-5)
