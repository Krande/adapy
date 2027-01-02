"""native_ifc_to_glb accounts for every product: a body the native converter drew nothing for is
returned in ``dropped`` and logged, never folded into ``total == solids``."""

import sys
import types

from ada.cadit.ifc import native_ifc_to_glb as mod


def _fake_adacpp(monkeypatch, report=None):
    cad = types.SimpleNamespace()
    if report is not None:
        cad.last_stream_ifc_to_glb_report = lambda: report
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))


def test_dropped_products_are_returned_and_logged(monkeypatch):
    from ada.cad.adacpp_caps import override_adacpp_caps

    dropped = [{"id": 12, "guid": "g12", "name": "plate_a", "type": "IFCPLATE"}]
    _fake_adacpp(monkeypatch, {"total": 5, "written": 4, "curve_only": 0, "dropped": dropped})
    warned = []
    monkeypatch.setattr(mod.logger, "warning", lambda msg, *a: warned.append(msg % a))
    with override_adacpp_caps(ifc_to_glb_report=True):
        res = mod._accounting(4, "out.glb")
    assert res == {"solids": 4, "total": 5, "skipped": 1, "dropped": dropped}
    assert len(warned) == 1 and "plate_a" in warned[0] and "NOT in out.glb" in warned[0]


def test_curve_only_bodies_are_not_skipped(monkeypatch):
    from ada.cad.adacpp_caps import override_adacpp_caps

    _fake_adacpp(monkeypatch, {"total": 5, "written": 4, "curve_only": 1, "dropped": []})
    with override_adacpp_caps(ifc_to_glb_report=True):
        assert mod._accounting(4, "out.glb") == {"solids": 4, "total": 5, "skipped": 0, "dropped": []}


def test_an_older_build_reports_what_it_wrote(monkeypatch):
    from ada.cad.adacpp_caps import override_adacpp_caps

    _fake_adacpp(monkeypatch)
    with override_adacpp_caps(ifc_to_glb_report=False):
        assert mod._accounting(3, "out.glb") == {"solids": 3, "total": 3, "skipped": 0, "dropped": []}
