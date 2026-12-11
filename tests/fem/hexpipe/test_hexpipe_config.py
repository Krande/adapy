import dataclasses
import json
import pathlib

import pytest

from ada.fem.hexpipe.config import DROPPED_ENV, LEGACY_ENV, HexPipeConfig

# The prototype's env defaults (code default, or the reference run's value where it set one: marked "run").
DEFAULTS = {
    "HEXPIPE_BACKEND": "adacpp",  # run (code: gmsh)
    "CAE_NATIVE": True,  # run
    "CAE_NATIVE_IMPRINT": True,  # run
    "CAE_NATIVE_FUSE": True,  # run
    "NC_CLASSIFIER": True,
    "NC_SECTION": "native",
    "NC_SECTION_SLIVER": 2e-3,
    "CAE_SAFE": True,
    "HEXPIPE_CLOSED_CHECK": True,
    "HEXPIPE_INPUT": "reconstructed",
    "HEXPIPE_FUZZY": 1e-4,  # run (code: 0)
    "HEXPIPE_CONTACT": 1e-4,  # run
    "HEXPIPE_HEAL": 1e-5,  # run (code: 0)
    "RC_TOL": 0.003,
    "RC_ALIGN_TOL": 0.0,  # run (code: 1.5e-3)
    "RC_ANGLED_TOL": 0.03,
    "RC_COLLINEAR": 2e-5,
    "RC_PAR": 1e-4,
    "RC_PERP": 2e-3,
    "RC_VERTEX_SNAP": 1.5e-3,
    "RC_EDGE_SNAP": True,
    "RC_ROT_MAX": 0.01,
    "RC_ROT_MODE": "multi",
    "RC_ROT_OPEN": 1e-6,
    "RC_JOURNAL_MOVE": 0.02,
    "RC_LAYERS": True,
    "RC_MICRO_EDGE": 1e-5,
    "RC_SLIVER_FACE": 5e-5,
    "RC_OVERLAP": 0.006,
    "RC_OVERLAP_RULE": "thicker",
    "RC_RESOLVE_OVERLAPS": True,
    "RC_FIT_SOLIDS": True,
    "RC_CONDITION_SOLIDS": True,
    "RC_CONTACT_CHECK": True,
    "RC_CONTACT_EPS": 1e-6,
    "RC_CONTACT_RIGID": ("orientation_snap", "plane_snap", "edge_align"),
    "RC_CONTACT_SITES": 4,
    "RC_FUSE_FUZZY": 0.0,
    "CAE_INPUT_MICRO": 2e-9,
    "CAE_INPUT_SLIVER": 0.0,
    "CAE_TOL_BAD": 5e-5,
    "CAE_TOL_MAX": 2e-5,
    "CAE_UNITE_OVERLAPS": True,
    "HEXPIPE_PASSES": 8,
    "HEXPIPE_MIN_CUT": 0.005,
    "CAE_PAR_SWEEP_ROUNDS": 12,
    "CAE_PAR_PROCS": None,
    "CAE_WORKER_SECONDS": 900.0,
    "CAE_BUDGET_SECONDS": 0.0,
    "CAE_LOOP_SECONDS": 0.0,
    "CAE_OPT_BUDGET": -1.0,
    "CAE_SWEEPLOOP": True,
    "CAE_SWEEP_ITERS": 6,
    "CAE_SWEEP_MIN": 2e-3,
    "CAE_SWEEP_DIRTY": True,
    "CAE_PASSES": 6,
    "CAE_CROSS": True,
    "CAE_PRETEST": True,
    "CAE_SELFCHECK": True,
    "CAE_ANALYSE_CACHE": True,
    "CAE_RESHARE": True,
    "CAE_ARC_CUTS": False,
    "CAE_CUSP_CUTS": True,
    "CAE_CUSP_DEG": 12.0,
    "CAE_CUSP_GAP": 0.010,
    "CAE_RING_TEST": True,
    "CAE_EXTEND_MIN": 1e-3,
    "CAE_SPLIT_FUZZY": 0.0,
    "CAE_VOL_RTOL": 5e-5,
    "CAE_PHASE_VOL_RTOL": 1e-3,
    "CAE_TOL_ACCEPT": 1e-4,
    "CAE_SLIVER_CELL": 1e-9,
    "CAE_SLIVER_MERGE": True,
    "CAE_MIRROR": True,
    "CAE_MIRROR_FEATURE": 0.05,
    "CAE_MIRROR_NEAR": 0.9,
    "CAE_MIRROR_TOL": 5e-4,
    "CAE_CAP_CORNER_DEG": 8.0,
    "CAE_CAP_CORNER_MIN_VOL": 1e-4,
    "CAE_CAP_CORNER_WIDTH": 5e-3,
    "CAE_CAP_IMPRINT_CUTS": True,
    "CAE_SIDE_ITERS": 4,
    "CAE_SIDE_MIN": 5e-3,
    "CAE_SIDE_MIN_VOL": 2e-6,
    "CAE_SIDE_SECONDS": 300.0,
    "CAE_SOLID_LEVELS": True,
    "CAE_SOLID_LEVEL_DEG": 1.0,
    "CAE_SOLID_LEVEL_MAX": 12,
    "CAE_SOLID_LEVEL_MIN": 2e-3,
    "CAE_SOLID_SWEEP": False,
    "CAE_SOLID_REFINE": False,
    "CAE_SMALL_PLATE": 0.012,
    "CAE_SMALL_PLATE_CUTS": 6,
    "CAE_MESHER_TEST": True,
    "CAE_FUZZY": 1e-5,
    "CAE_FUZZY_WIDE": 10.0,
    "CAE_IMPRINT_FUZZY": None,
    "CAE_IMPRINT_LOCAL": True,
    "CAE_IMPRINT_SHARED": True,
    "CAE_IMPRINT_FACES": True,
    "CAE_IMPRINT_EDGES": False,
    "CAE_IMPRINT_LEAN": True,
    "HEXPIPE_VCREVICE": True,
    "CAE_SKETCH_FILL": True,
    "CAE_SELF_FILL": True,
    "CAE_FILL_BOTH": False,
    "CAE_FILL_CLEAR": 1e-3,
    "CAE_FILL_LOST": 2e-5,
    "CAE_FILL_MAX_CELLS": 800,
    "CAE_FILL_MAX_CURVED": 16,
    "CAE_FILL_MAX_REL": 0.02,
    "CAE_FILL_MAX_WORK": 3000,
    "CAE_FILL_PAD": 6e-3,
    "CAE_FILL_SECONDS": 25.0,
    "CAE_FILL_TOL": 2.5e-4,
    "HEXPIPE_CLASSIFY_DIRS": 3,
    "HEXPIPE_CLASSIFY_SECONDS": 900.0,
    "CAE_MESH_SIZE": 0.05,
    "CAE_MESH_LAYERS": 2,
    "CAE_MESH_LAYER_SIZE": None,
    "CAE_MESH_VT": None,
    "TOPO_VT": None,
    "TOPO_VT_REL": 0.1,
    "TOPO_AR_INPLANE": 3.0,
    "TOPO_SIDE_TILT_DEG": 25.0,
    "TOPO_WELD_REL": 0.2,
    "TOPO_MAX_SOURCE_FACES": 8,
    "TOPO_SHORT_EDGE_REL": 0.1,
    "TOPO_CAP_REPAIR_Q": 0.25,
    "TOPO_SEAM_DEG": 45.0,
    "TOPO_FLAT_CORNER_DEG": 0.0,
    "TOPO_MIN_SJ": 0.1,
    "TOPO_MAX_AR": 50.0,
    "TOPO_CAP_PRECHECK": True,
    "TOPO_CAP_SMOOTHING": True,
    "TOPO_CELL_RETRY": True,
    "TOPO_CELL_RETRY_TRI": True,
    "TOPO_CLOSE_GAP": True,
    "TOPO_SIDE_STACK": True,
    "TOPO_REFINE_CUTS": True,
    "HEXPIPE_REFINE_ROUNDS": 4,
    "HEXPIPE_REFINE_SECONDS": 1500.0,
    "HEXPIPE_REFINE_PATIENCE": 1,
    "CAE_REFINE_MIN": 5e-3,
    "CAE_REFINE_MIN_VOL": 2e-5,
    "CAE_REFINE_EXTENT_PAD": 2e-3,
    "CAE_DUMP": None,
    "HEXPIPE_DUMP_SPLITS": None,
    "CAE_PROGRESS": None,
    "CAE_PROGRESS_ALL": False,
    "NC_TRACE": False,
}

# The prototype has 247 env switches: each is either carried (LEGACY_ENV) or dropped (DROPPED_ENV).
N_LEGACY_SWITCHES = 247


def _get(cfg, env):
    sec, key = LEGACY_ENV[env]
    return getattr(getattr(cfg, sec), key)


def test_defaults_match_the_reference_table():
    cfg = HexPipeConfig()
    assert set(DEFAULTS) == set(LEGACY_ENV)
    for env, expected in DEFAULTS.items():
        assert _get(cfg, env) == expected, env


def test_every_legacy_switch_is_kept_or_dropped_once():
    dropped = [n for names in DROPPED_ENV.values() for n in names]
    assert len(dropped) == len(set(dropped))
    assert not set(dropped) & set(LEGACY_ENV)
    assert len(LEGACY_ENV) + len(dropped) == N_LEGACY_SWITCHES


def test_from_env_with_the_reference_run_settings_gives_the_defaults():
    env = {
        "HEXPIPE_BACKEND": "adacpp",
        "CAE_NATIVE": "1",
        "CAE_NATIVE_IMPRINT": "1",
        "CAE_NATIVE_FUSE": "1",
        "CAE_SAFE": "1",
        "HEXPIPE_FUZZY": "1e-4",
        "HEXPIPE_CONTACT": "1e-4",
        "HEXPIPE_HEAL": "1e-5",
        "RC_ALIGN_TOL": "0",
        # dropped switches are ignored
        "HEXPIPE_CONTACT_EXT": "0",
        "HEXPIPE_PP_EDGEEXT": "0",
        "HEXPIPE_GLUE_SECONDS": "240",
        "HEXPIPE_PARTITION": "perplate",
    }
    assert HexPipeConfig.from_env(env) == HexPipeConfig()


def test_from_env_maps_and_parses():
    env = {
        "CAE_MESH_SIZE": "0.1",
        "CAE_MESH_LAYERS": "3",
        "CAE_MIRROR": "0",
        "TOPO_CELL_RETRY": "false",
        "RC_CONTACT_RIGID": "plane_snap, edge_align",
        "CAE_PAR_PROCS": "4",
        "CAE_IMPRINT_FUZZY": "",
        "CAE_MESH_VT": "1e-3",
        "TOPO_VT": "2e-3",
        "CAE_DUMP": "dumps",
        "HEXPIPE_REFINE_ROUNDS": "0",
    }
    cfg = HexPipeConfig.from_env(env)
    assert cfg.mesh.element_size == 0.1
    assert cfg.mesh.min_layers == 3
    assert cfg.partition.mirror is False
    assert cfg.mesh.cell_retry is False
    assert cfg.reconstruct.contact_rigid == ("plane_snap", "edge_align")
    assert cfg.partition.procs == 4
    assert cfg.conform.imprint_fuzzy is None
    assert cfg.mesh.vt == 2e-3  # TOPO_VT wins over CAE_MESH_VT
    assert cfg.report.dump_dir == "dumps"
    assert cfg.refine.rounds == 0
    assert cfg.kernel == HexPipeConfig().kernel


def test_from_env_rejects_a_bad_boolean():
    with pytest.raises(ValueError, match="CAE_MIRROR"):
        HexPipeConfig.from_env({"CAE_MIRROR": "maybe"})


def test_from_env_reads_the_process_environment(monkeypatch):
    monkeypatch.setenv("HEXPIPE_REFINE_PATIENCE", "3")
    assert HexPipeConfig.from_env().refine.patience == 3


def test_dict_and_json_round_trip():
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.02, "vt": 1e-3}, partition={"procs": 8})
    d = cfg.to_dict()
    assert set(d) == {"kernel", "reconstruct", "adjust", "partition", "conform", "classify", "mesh", "refine", "report"}
    assert HexPipeConfig.from_dict(json.loads(json.dumps(d))) == cfg
    assert HexPipeConfig.from_dict({}) == HexPipeConfig()
    assert HexPipeConfig.from_dict({"refine": {"rounds": 2}}).refine.rounds == 2


def test_from_dict_rejects_unknown_keys():
    with pytest.raises(KeyError):
        HexPipeConfig.from_dict({"mesh": {"no_such_field": 1}})
    with pytest.raises(KeyError):
        HexPipeConfig.from_dict({"no_such_section": {}})


def test_config_is_frozen():
    cfg = HexPipeConfig()
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.mesh.element_size = 1.0  # type: ignore[misc]


PKG = pathlib.Path(__import__("ada.fem.hexpipe", fromlist=["x"]).__file__).parent
KERNEL_IMPORTS = ("OCC", "gmsh", "adacpp", "ifcopenshell", "build123d", "cadquery")


def test_no_kernel_imports_and_no_env_reads_outside_from_env():
    for py in PKG.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        # the mesher meshes with gmsh (its geometric questions still go to the CAD backend)
        banned = [k for k in KERNEL_IMPORTS if not (k == "gmsh" and py.parent.name == "mesh")]
        for line in text.splitlines():
            s = line.strip()
            if s.startswith(("import ", "from ")):
                assert not any(k in s.split() or any(w.startswith(k + ".") for w in s.split()) for k in banned), (
                    py.name,
                    s,
                )
        if py.name != "config.py":
            assert "os.environ" not in text and "getenv" not in text, py.name
    cfg_text = (PKG / "config.py").read_text(encoding="utf-8")
    assert cfg_text.count("os.environ") == 1  # in from_env only
    assert "getenv" not in cfg_text


def test_models_and_config_import_nothing_from_the_package():
    for name in ("models.py", "config.py"):
        text = (PKG / name).read_text(encoding="utf-8")
        assert "from ." not in text and "ada.fem.hexpipe" not in text, name
