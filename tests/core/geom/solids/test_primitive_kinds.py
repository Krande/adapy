import pytest

import ada
from ada.geom import solids as geo_so


@pytest.mark.parametrize(
    "prim, kind",
    [
        pytest.param(lambda: ada.PrimBox("my_box", (0, 0, 0), (1, 1, 1)), geo_so.Box, id="box"),
        pytest.param(lambda: ada.PrimCone("my_cone", (0, 0, 0), (0, 0, 1), 1.0), geo_so.Cone, id="cone"),
        pytest.param(lambda: ada.PrimCyl("my_cyl", (0, 0, 0), (0, 0, 1), 1.0), geo_so.Cylinder, id="cylinder"),
        pytest.param(lambda: ada.PrimSphere("my_sphere", (0, 0, 0), 1.0), geo_so.Sphere, id="sphere"),
    ],
)
def test_primitive_solid_geom_is_its_own_kind(prim, kind):
    assert isinstance(prim().solid_geom().geometry, kind)
