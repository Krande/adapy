import pytest

import ada

# meshio is now an optional bridge dep — skip the whole module when
# the meshio-bridge extras aren't installed.
pytest.importorskip("meshio")


def test_read_write_code_aster_to_xdmf(example_files, tmp_path):
    a = ada.from_fem(example_files / "fem_files/code_aster/box.med", fem_converter="meshio")
    a.to_fem("box_xdmf", fem_format="xdmf", fem_converter="meshio", overwrite=True, scratch_dir=tmp_path)
