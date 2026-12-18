import pytest

import ada
from ada.config import Config
from ada.fem.formats.general import FEATypes, write_to_fem
from ada.fem.formats.utils import default_fem_res_path


def _assembly():
    a = ada.Assembly("A")
    p = ada.Part("P")
    a.add_part(p)
    bm = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300")
    p.add_beam(bm)
    p.fem = bm.to_fem_obj(0.5, "line")
    return a


def test_write_to_fem_accepts_the_format_as_a_string(tmp_path):
    a = _assembly()
    write_to_fem(a, "m", "abaqus", True, "default", tmp_path, None, False)
    assert list((tmp_path / "m").rglob("*.inp"))


def test_write_to_fem_rejects_an_unknown_format_string(tmp_path):
    with pytest.raises(ValueError, match="abaqus"):
        write_to_fem(_assembly(), "m", "nonsense", True, "default", tmp_path, None, False)


def test_opencourant_has_a_default_exe_path_key():
    assert "opencourant" in Config().fea_fem_exe_paths


def test_usfos_is_write_only(tmp_path):
    assert default_fem_res_path("m", scratch_dir=tmp_path).get(FEATypes.USFOS) is None
    assert default_fem_res_path("m", scratch_dir=tmp_path, fem_format=FEATypes.USFOS) is None
    with pytest.raises(NotImplementedError, match="Usfos"):
        _assembly().to_fem("m", "usfos", scratch_dir=tmp_path, execute=True)
