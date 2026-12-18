import numpy as np
import pytest

import ada
from ada import Placement
from ada.cad.inspect import faces_with_normal, points_of
from ada.core.utils import set_list_first_position_elem
from ada.geom import solids as geo_so

_SQUARE = [(0, 0), (0, 5), (5, 5), (5, 0)]
_XY = dict(xdir=(1, 0, 0), zdir=(0, 0, 1))
_XZ = dict(xdir=(1, 0, 0), zdir=(0, -1, 0))
_YZ = dict(xdir=(0, 1, 0), zdir=(1, 0, 0))


@pytest.fixture
def place2() -> Placement:
    return Placement(origin=(0, 0, 0), **_XZ)


def _same_plate(pl: ada.Plate, pl_r: ada.Plate):
    place, place_r = pl.poly.orientation, pl_r.poly.orientation
    assert place_r.xdir.is_equal(place.xdir)
    assert place_r.ydir.is_equal(place.ydir)
    assert place_r.zdir.is_equal(place.zdir)
    assert place_r.origin.is_equal(place.origin)
    for p1, p2 in zip(pl.poly.points2d, pl_r.poly.points2d):
        assert p1.is_equal(p2)


@pytest.mark.parametrize(
    "plate",
    [
        pytest.param(lambda: ada.Plate("pl", _SQUARE, 20e-3, orientation=Placement(origin=(0, 0, 0), **_XY)), id="xy"),
        pytest.param(lambda: ada.Plate("pl", _SQUARE, 20e-3, orientation=Placement(origin=(0, 0, 0), **_XZ)), id="xz"),
        pytest.param(
            lambda: ada.Plate("pl", _SQUARE, 20e-3, orientation=Placement(origin=(0, 0, 1), **_XY)), id="xy-offset"
        ),
        pytest.param(
            lambda: ada.Plate("pl", _SQUARE, 20e-3, orientation=Placement(origin=(0, 0, 3), **_XZ)), id="xz-offset"
        ),
        pytest.param(
            lambda: ada.Plate(
                "pl", [(0, 0), (0, 1), (1, 1), (1, 0)], 0.01, origin=(4, 0, 4), normal=(0, -1, 0), xdir=(1, 0, 0)
            ),
            id="origin-normal-xdir",
        ),
    ],
)
def test_flat_plate_shell_points_rebuild_the_plate(plate):
    pl = plate()
    verts = set_list_first_position_elem(points_of(pl.shell_occ()), tuple(pl.poly.origin))

    # Feed the points back to the Plate constructor: the plate is the same
    _same_plate(pl, ada.Plate.from_3d_points("pl_r", verts, 20e-3, xdir=pl.poly.xdir))


@pytest.mark.parametrize("axes", [pytest.param(_XZ, id="xz"), pytest.param(_YZ, id="yz")])
def test_flat_plate_solid_face_points_rebuild_the_plate(axes):
    pl = ada.Plate("pl", _SQUARE, 20e-3, orientation=Placement(origin=(0, 0, 0), **axes))
    occ_faces = list(faces_with_normal(pl.solid_occ(), pl.poly.normal, point_in_plane=pl.poly.origin))
    verts = set_list_first_position_elem(points_of(occ_faces[0]), tuple(pl.poly.origin))

    _same_plate(pl, ada.Plate.from_3d_points("pl_r", verts, 20e-3, xdir=axes["xdir"]))

    nodes = {tuple(n.p) for n in pl.nodes}
    assert set(verts) == nodes

    segment_points = set()
    for seg in pl.poly.segments3d:
        segment_points.add(tuple(seg.p1))
        segment_points.add(tuple(seg.p2))

    assert nodes == segment_points


def test_2ifc_simple(place2):
    pl2 = ada.Plate("MyPl2", [(0, 0, 0.2), (5, 0, 0.2), (5, 5), (0, 5)], 20e-3, orientation=place2)
    seg_list = pl2.poly.segments
    seg1 = seg_list[0]
    assert len(pl2.poly.segments) == 6
    assert type(seg1) is ada.ArcSegment

    # (ada.Assembly("ExportedPlates") / (ada.Part("MyPart") / pl2)).to_ifc(test_dir / "my_plate_poly.ifc")


def test_triangle(tmp_path):
    points2d = [(0, 0), (1, 0, 0.1), (0.5, 0.5)]
    orientation = Placement()
    pl = ada.Plate("test", points2d, 20e-3, orientation=orientation)
    plates = [pl]

    a = ada.Assembly() / [ada.Part("te") / plates]
    a.to_ifc(tmp_path / "triangle_plates_no_rot.ifc", validate=True)

    assert len(pl.poly.segments) == 4
    geom = pl.solid_geom()
    assert isinstance(geom.geometry, geo_so.ExtrudedAreaSolid)

    for alpha in (30, 60, 90):
        new_orientation = orientation.rotate([1, 0, 0], alpha)
        pl.parent.add_plate(ada.Plate(f"rot{alpha}", points2d, 20e-3, orientation=new_orientation))

    # a.to_stp(test_dir / "triangle_plates.stp")
    # a.to_ifc(test_dir / "triangle_plates_rot.ifc", validate=True)


def test_floaty_input_ex1():
    origin = np.array([362237.0037951513, 100000.0, 560985.9095763591])
    csys = [
        [0.0, -1.0, 0.0],
        [-0.4626617625735456, 0.0, 0.8865348799975894],
        [-0.8865348799975894, 0.0, -0.4626617625735456],
    ]
    local_points2d = [
        [4.363213751783499e-11, 229.80445306040926],
        [1.4557793281525672e-11, -57.217605078163196],
        [2.912511939794014e-11, -207.22885580839431],
        [-330.0, -207.25, -4.518217213237464e-11],
        [-400.0, -122.2, 50.0],
        [-400.0, 42.79, 50.0],
        [-325.0, 267.83, 50.0],
        [-85.00004587126028, 650.0198678083951, 24.999999999931404],
        [-35.0, 650.02, -7.881391015070461e-12],
        [-35.0, 350.1],
        [-15.14, 261.52],
    ]
    thick = 30.0

    pl = ada.Plate("test", local_points2d, thick, origin=origin, normal=csys[2], xdir=csys[0], units="mm")

    # a = ada.Assembly(units="mm") / pl
    # a.units = "m"
    # a.to_ifc(test_dir / "error_plate.ifc")

    assert pl.poly.origin == pytest.approx(origin)
    assert pl.poly.normal == pytest.approx(csys[2])


def test_ex2():
    origin = [362857.44778571784, 100000.0, 561902.5557556185]
    csys = [
        [0.0, 1.0, 0.0],
        [-0.9756456931466083, 0.0, 0.2193524138104576],
        [0.2193524138104576, 0.0, 0.9756456931466083],
    ]
    local_points2d = [
        [-35.000000000029075, 246.8832348783828],
        [-15.0, 154.3],
        [6.4472604556706474e-15, 74.98044924694155],
        [0.0, -170.7],
        [-3.376144703353855e-14, -320.6997855533479],
        [-330.0, -320.7, -1.0189517968329821e-10],
        [-400.0, -235.7, 50.0],
        [-400.0, -70.7, 50.0],
        [-325.0, 154.3, 50.0],
        [-85.00004587117287, 500.03303441608927, 24.99999999997542],
        [-34.99999999999994, 500.0330344161669, -7.881391015070461e-12],
    ]
    thick = 30
    pl = ada.Plate("test2", local_points2d, thick, origin=origin, normal=csys[2], xdir=csys[0], units="mm")
    assert pl.poly.origin == pytest.approx(origin)
    # a = (ada.Assembly(units="mm") / [ada.Part("te", units="mm") / pl]).to_ifc(test_dir / "error_plate2.ifc")
