"""Unit tests for vectorized hexpipe FEA solver runner (mesh loading, target resolution, deck writing, comparison)."""

from __future__ import annotations

import json
import struct

import h5py
import numpy as np

from ada.fem.hexpipe.solve import (
    MESH_VOL_MAGIC,
    compare_all_solvers,
    compare_solver_summaries,
    load_volume_mesh,
    resolve_setup,
    write_abaqus_deck,
    write_code_aster_deck,
    write_sestra_deck,
)


def _write_mini_mesh_vol(path):
    """Write a 1-element hex8 ADAMVOL1 mesh.vol.bin spanning [0, 1]^3."""
    nodes = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
            [1.0, 1.0, 1.0],
            [0.0, 1.0, 1.0],
        ],
        dtype="<f8",
    )
    conn = np.array([[0, 1, 2, 3, 4, 5, 6, 7]], dtype="<i4")
    nb = nodes.tobytes()
    cb = conn.tobytes()
    header = {
        "schema": "ada.hexpipe/mesh-vol@1",
        "units": "m",
        "nodes": {"offset": 0, "count": 8},
        "blocks": [{"type": "hex8", "cell": 1, "offset": len(nb), "count": 1}],
    }
    hb = json.dumps(header).encode("utf-8")
    pad = ((12 + len(hb) + 7) & ~7) - (12 + len(hb))
    path.write_bytes(MESH_VOL_MAGIC + struct.pack("<I", len(hb)) + hb + b"\x00" * pad + nb + cb)


def test_load_resolve_and_write_abaqus_and_code_aster(tmp_path):
    vol_path = tmp_path / "mesh.vol.bin"
    _write_mini_mesh_vol(vol_path)
    mesh = load_volume_mesh(vol_path)
    assert mesh.n_nodes == 8
    assert mesh.n_elements == 1

    setup_doc = {
        "schema": "ada.hexpipe/fea-setup@1",
        "name": "cube-test",
        "material": {"name": "STEEL_S355", "E": 210e9, "nu": 0.3, "rho": 7850.0},
        "loadCases": [{"id": "lc-1", "name": "LC1"}],
        "activeLoadCaseId": "lc-1",
        "bcs": [
            {
                "id": "bc-1",
                "name": "Bottom",
                "enabled": True,
                "dofs": [True, True, True, False, False, False],
                "values": [0, 0, 0, 0, 0, 0],
                "target": {"kind": "mesh-node", "nodeIds": [0, 1, 2, 3]},
            }
        ],
        "loads": [
            {
                "kind": "nodal-force",
                "id": "ld-1",
                "name": "Top Force",
                "enabled": True,
                "loadCaseId": "lc-1",
                "target": {"kind": "mesh-node", "nodeIds": [4, 5, 6, 7]},
                "force": [0.0, 0.0, -40000.0],
                "moment": [0.0, 0.0, 0.0],
                "mode": "total",
            },
            {
                "kind": "gravity",
                "id": "ld-2",
                "name": "Gravity",
                "enabled": True,
                "loadCaseId": "lc-1",
                "accel": [0.0, 0.0, -9.81],
                "target": None,
            },
        ],
        "couplings": [],
    }

    resolved = resolve_setup(mesh, setup_doc)
    assert len(resolved.bcs) == 1
    assert len(resolved.loads) == 2
    assert not resolved.warnings

    inp_path = write_abaqus_deck(mesh, resolved, tmp_path / "abq", "cube_abq")
    inp_text = inp_path.read_text(encoding="utf-8")
    assert "*ELEMENT, TYPE=C3D8R, ELSET=E_HEX8" in inp_text
    assert "*BOUNDARY" in inp_text
    assert "*CLOAD" in inp_text
    assert "LDN_1, 3, -10000" in inp_text
    assert "*DLOAD" in inp_text

    med_path, comm_path, export_path = write_code_aster_deck(mesh, resolved, tmp_path / "ca", "cube_ca", cpus=2)
    assert med_path.exists() and comm_path.exists() and export_path.exists()
    with h5py.File(med_path, "r") as hf:
        assert "ENS_MAA/cube_ca" in hf
        assert "FAS/cube_ca/NOEUD" in hf
        assert "FAS/cube_ca/ELEME" in hf
    comm_text = comm_path.read_text(encoding="utf-8")
    assert "MODELISATION='3D'" in comm_text
    assert "FORCE_NODALE=_F(GROUP_NO='LDN_1', FZ=-10000)" in comm_text
    assert "PESANTEUR=" in comm_text

    fem_path, sestra_inp = write_sestra_deck(mesh, resolved, tmp_path / "ses", "cube_ses")
    assert fem_path.exists() and sestra_inp.exists()
    fem_text = fem_path.read_text(encoding="ascii")
    assert "GNODE   " in fem_text
    assert "GCOORD  " in fem_text
    assert "GELMNT1 " in fem_text
    assert "GELREF1 " in fem_text
    assert "BNBCD   " in fem_text
    assert "BGRAV   " in fem_text
    assert "BNLOAD  " in fem_text
    assert "IEND    " in fem_text
    assert "INAM  cube_ses" in sestra_inp.read_text(encoding="ascii")

    cmp = compare_solver_summaries(
        {"steps": [{"max_u_mm": 1.000, "p99_vmis_mpa": 100.0, "max_vmis_mpa": 120.0, "rf_sum_n": [0.0, 0.0, 40000.0]}]},
        {"steps": [{"max_u_mm": 1.005, "p99_vmis_mpa": 101.0, "max_vmis_mpa": 121.0, "rf_sum_n": [0.0, 0.0, 40000.0]}]},
    )
    assert cmp["max_u_rel_diff_pct"] == 0.5
    assert cmp["rf_rel_diff_pct"] == 0.0

    cmp3 = compare_all_solvers(
        {
            "abaqus": {
                "steps": [
                    {"max_u_mm": 1.000, "p99_vmis_mpa": 100.0, "max_vmis_mpa": 120.0, "rf_sum_n": [0.0, 0.0, 40000.0]}
                ]
            },
            "code_aster": {
                "steps": [
                    {"max_u_mm": 1.002, "p99_vmis_mpa": 101.0, "max_vmis_mpa": 121.0, "rf_sum_n": [0.0, 0.0, 40000.0]}
                ]
            },
            "sestra": {
                "steps": [
                    {"max_u_mm": 1.001, "p99_vmis_mpa": 100.5, "max_vmis_mpa": 120.5, "rf_sum_n": [0.0, 0.0, 40000.0]}
                ]
            },
        }
    )
    assert cmp3["solvers"] == ["abaqus", "code_aster", "sestra"]
    assert "abaqus_vs_sestra" in cmp3["pairs"]
    assert cmp3["pairs"]["abaqus_vs_sestra"]["max_u_rel_diff_pct"] == 0.1
