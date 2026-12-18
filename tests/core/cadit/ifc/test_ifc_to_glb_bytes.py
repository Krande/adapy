import io

import numpy as np
import pytest

import ada


def _two_beam_ifc(tmp_path):
    a = ada.Assembly("A") / [
        ada.Part("P")
        / [
            ada.Beam("b1", (0, 0, 0), (1, 0, 0), "IPE300"),
            ada.Beam("b2", (100, 50, 20), (101, 50, 20), "IPE300"),
        ]
    ]
    path = tmp_path / "two.ifc"
    a.to_ifc(path, validate=False)
    return str(path)


def test_products_are_meshed_at_their_world_positions(tmp_path):
    import trimesh

    from ada.cadit.ifc.backend import ifcopenshell_ifc_to_glb_bytes

    stats = {}
    glb = ifcopenshell_ifc_to_glb_bytes(_two_beam_ifc(tmp_path), stats=stats)
    scene = trimesh.load(io.BytesIO(glb), file_type="glb")
    assert stats["solids"] == 2
    centres = sorted((np.asarray(g.bounds).mean(axis=0) for g in scene.dump()), key=lambda c: c[0])
    assert np.linalg.norm(centres[1] - centres[0]) > 90


def test_a_refused_world_coordinate_setting_raises(tmp_path, monkeypatch):
    import ifcopenshell.geom

    from ada.cadit.ifc.backend import ifcopenshell_ifc_to_glb_bytes

    class Refusing:
        def set(self, name, value):
            raise RuntimeError("Setting not available")

    path = _two_beam_ifc(tmp_path)
    monkeypatch.setattr(ifcopenshell.geom, "settings", lambda *a, **k: Refusing())
    with pytest.raises(RuntimeError, match="use-world-coords"):
        ifcopenshell_ifc_to_glb_bytes(path)
