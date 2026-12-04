"""A fixed-reference sweep (a routed duct / cable-tray run, a curved beam) is written where it is.

adapy's sweep states its directrix in the object's own coordinates and only records the profile's
start frame in ``position``; IFC applies ``Position`` to the directrix. Writing the start frame as
``Position`` placed the directrix a second time, and every routed run landed metres off in any IFC
reader. ``plan.sweeps`` restates the sweep with IFC's semantics for every writer."""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.cadit.ifc.plan.sweeps import (
    adapy_fixed_reference_sweep,
    ifc_fixed_reference_sweep,
)
from ada.geom import curves as geo_cu


def _run(open_channel: bool = False):
    """A cable-tray run with a horizontal bend, well away from the origin."""
    from ada.topology.routing import _SweptRun

    pts = [(10.0, 20.0, 5.0), (12.0, 20.0, 5.0), (12.3, 20.3, 5.0)]
    curve = geo_cu.IndexedPolyCurve(
        [geo_cu.Edge(pts[0], pts[1]), geo_cu.ArcLine(pts[1], (12.2121, 20.0879, 5.0), pts[2])]
    )
    return _SweptRun("run", pts[0], pts[2], curve, "UNP200", open_channel=open_channel)


def _model_points(beam) -> np.ndarray:
    """The sweep's surface sample points as the NGEOM / OCC paths frame them."""
    from ada.cadit.ngeom.serialize import _Encoder, general_directrix_frames

    g = beam.solid_geom().geometry
    org, dx, dy = general_directrix_frames(g.directrix, g.fixed_reference)
    prof = [np.asarray(p, float)[:2] for p in _Encoder._loop_points_3d(g.swept_area.outer_curve)]
    return np.array([org[i] + p[0] * dx[i] + p[1] * dy[i] for i in range(len(org)) for p in prof])


def test_ifc_statement_has_no_second_placement():
    frs = _run().solid_geom().geometry
    ifc = ifc_fixed_reference_sweep(frs)
    assert ifc.position is None
    assert ifc.directrix is frs.directrix
    assert np.allclose(ifc.fixed_reference, (0.0, 0.0, 1.0))


def test_ifc_statement_reads_back_to_the_same_sweep():
    frs = _run(open_channel=True).solid_geom().geometry
    ifc = ifc_fixed_reference_sweep(frs)
    back = adapy_fixed_reference_sweep(ifc.swept_area, ifc.position, ifc.directrix, ifc.fixed_reference)
    a = [tuple(np.round(p[:2], 9)) for p in frs.swept_area.outer_curve.get_points()]
    b = [tuple(np.round(p[:2], 9)) for p in back.swept_area.outer_curve.get_points()]
    assert sorted(a) == sorted(b)
    assert np.allclose(back.fixed_reference, frs.fixed_reference)


def test_ifcopenshell_writer_places_the_run_where_it_is(tmp_path):
    pytest.importorskip("ifcopenshell")
    import ifcopenshell
    import ifcopenshell.geom

    beam = _run()
    a = ada.Assembly("Runs") / (ada.Part("Systems") / beam)
    want = _model_points(beam)
    path = tmp_path / "run.ifc"
    a.to_ifc(path, file_obj_only=False, writer="ifcopenshell")

    f = ifcopenshell.open(str(path))
    product = [p for p in f.by_type("IfcProduct") if p.Name == "run"][0]
    body = [r for r in product.Representation.Representations if r.RepresentationIdentifier == "Body"][0]
    assert body.Items[0].is_a("IfcFixedReferenceSweptAreaSolid")
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    v = np.asarray(ifcopenshell.geom.create_shape(settings, product, body).geometry.verts).reshape(-1, 3)
    # ifcopenshell 0.9 does not honour FixedReference when it builds the solid, so only the
    # extent is compared (the profile's roll is not): within the profile's size, not metres off.
    size = float(np.linalg.norm(want.max(0) - want.min(0)))
    centre_off = float(np.linalg.norm((v.min(0) + v.max(0)) / 2 - (want.min(0) + want.max(0)) / 2))
    assert centre_off < 0.25, f"the run is {centre_off:.2f} m off its place (run size {size:.2f} m)"
