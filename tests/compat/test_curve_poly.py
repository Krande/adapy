import pytest

from ada.api.curves import CurveOpen2d
from ada.cad import CadBackendName, backend_available, to_occ_shape


# On whether the KERNEL IS THERE, not on which one happens to be ACTIVE. Gating on the ambient
# backend meant this skipped in the compat env too -- the env that exists to run it -- because
# adacpp is what `active_backend()` auto-selects when nothing says otherwise. A compat test asks
# for its kernel; it does not wait to be handed one.
@pytest.mark.skipif(
    not backend_available(CadBackendName.OCC),
    reason="the x3dom display is pythonocc-only (display smoke test)",
)
def test_sweep_curve():
    from OCC.Display.WebGl import x3dom_renderer

    sweep_curve = [(1, 1, 0), (5, 5.0, 0.0, 1), (10, 1, 0)]
    curve = CurveOpen2d.from_3d_points(sweep_curve)
    my_renderer = x3dom_renderer.X3DomRenderer()
    # The wire is the active backend's shape; the renderer takes a pythonocc one
    my_renderer.DisplayShape(to_occ_shape(curve.occ_wire()), export_edges=True)
    # my_renderer.render()
