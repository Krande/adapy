"""XdmfWriter closes its HDF5 data file in write(), so the files read back straight away."""

import numpy as np
import pytest

pytest.importorskip("h5py")
pytest.importorskip("meshio")

from ada.fem.formats.xdmf import XdmfReader, XdmfWriter  # noqa: E402


def _write(writer):
    points = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]])
    cells = {"quad": np.array([[0, 1, 2, 3]], dtype=np.int64)}
    writer.add_points(points)
    writer.add_cells(cells)
    writer.add_point_data({"U": np.arange(12, dtype=float).reshape(4, 3)})
    return points


def test_write_then_read_round_trips(tmp_path):
    w = XdmfWriter(tmp_path / "m")
    points = _write(w)
    w.write()
    assert w.h5_file is None  # closed, so the data is on disk

    mesh = XdmfReader(tmp_path / "m.xdmf").read()
    assert np.allclose(mesh.points, points)
    assert mesh.cells[0].type == "quad"
    assert np.allclose(mesh.point_data["U"], np.arange(12, dtype=float).reshape(4, 3))


def test_context_manager_closes_the_data_file(tmp_path):
    with XdmfWriter(tmp_path / "m") as w:
        _write(w)
        h5 = w.h5_file
    assert not h5  # a closed h5py.File is falsy
    w.close()  # idempotent
