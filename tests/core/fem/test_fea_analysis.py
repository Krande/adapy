"""The ADA Studio FEA object (``ada.fea/analysis@1``): storage form, revisions, the split into one
analysis per deck, and its decks for every solver -- written from one object on one mesh."""

import json

import pytest

import ada
from ada.fem.analysis import (
    SCHEMA,
    FeaAnalysis,
    FeaAnalysisError,
    apply_setup,
    export_decks,
    split_by_analysis,
)

STATIC_AND_EIGEN = {
    "steps": [{"name": "grav", "type": "static"}, {"name": "modes", "type": "eigen", "num_modes": 5}],
    "boundary_conditions": [
        {"name": "fix", "target": {"axis": "x", "at": "min", "tol": 1e-6}, "dofs": [1, 2, 3, 4, 5, 6]}
    ],
    "loads": [
        {"name": "g", "type": "gravity", "acceleration": -9.81, "step": "grav"},
        {
            "name": "tip",
            "type": "point",
            "step": "grav",
            "target": {"axis": "x", "at": "max"},
            "dof": 3,
            "magnitude": -1000.0,
        },
    ],
    "solver": {"cpus": 1, "timeout_s": 900},
}


@pytest.fixture
def mesh(tmp_path):
    """A meshed IPE300 cantilever (x 0..2 m), as the viewer's Mesh writes it: a Sesam .FEM with no steps."""
    bm = ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300", ada.Material("S355"))
    p = ada.Part("cantilever") / bm
    a = ada.Assembly("cantilever") / p
    p.fem = bm.to_fem_obj(0.2, "line")
    a.to_fem("cantilever", "sesam", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    (path,) = (tmp_path / "cantilever").glob("*T1.FEM")
    return path


def test_round_trip_and_revision(mesh):
    obj = FeaAnalysis.new("cantilever", "fea-dev/cantileverT1.FEM", STATIC_AND_EIGEN, mesh)
    raw = json.loads(obj.dumps())
    assert raw["schema"] == SCHEMA and raw["revision"] == 1 and raw["mesh"]["format"] == "sesam"
    assert len(raw["mesh"]["sha256"]) == 64 and raw["mesh"]["size"] == mesh.stat().st_size
    back = FeaAnalysis.loads(obj.dumps())
    assert back.to_dict() == obj.to_dict()
    # a change of settings is a new revision; the same settings are not
    assert obj.with_setup(STATIC_AND_EIGEN).revision == 1
    changed = obj.with_setup({**STATIC_AND_EIGEN, "solver": {"cpus": 2}})
    assert changed.revision == 2 and changed.id == obj.id
    assert obj.batch_id == f"fea-{obj.id}" and obj.batch("k.adafea")["source"] == {
        "kind": "fea-object",
        "key": "k.adafea",
    }
    assert obj.run_reference() == {"id": obj.id, "name": "cantilever", "revision": 1, "mesh_sha256": obj.mesh.sha256}


def test_bad_objects_are_named():
    with pytest.raises(FeaAnalysisError) as e:
        FeaAnalysis.from_dict({"schema": "x", "name": "", "mesh": {}, "id": "?", "setup": {"stepz": []}})
    text = str(e.value)
    for part in ("schema", "mesh.key", "id", "name", "setup.stepz: unknown key"):
        assert part in text
    with pytest.raises(FeaAnalysisError, match="no step 'nope'"):
        FeaAnalysis.new("x", "m.FEM", {"steps": [{"name": "s", "type": "static"}], "loads": [{"step": "nope"}]})


def test_split_by_analysis_routes_each_load_with_its_step():
    parts = split_by_analysis(STATIC_AND_EIGEN)
    assert [label for label, _ in parts] == ["grav", "modes"]
    static, modes = (p for _, p in parts)
    assert [s["name"] for s in static["steps"]] == ["grav"] and len(static["loads"]) == 2
    assert [s["name"] for s in modes["steps"]] == ["modes"] and modes["loads"] == []
    assert static["boundary_conditions"] == modes["boundary_conditions"] == STATIC_AND_EIGEN["boundary_conditions"]
    # one analysis: whole
    (only,) = split_by_analysis({"steps": [{"name": "a", "type": "static"}, {"name": "b", "type": "static"}]})
    assert only[0] == "static" and len(only[1]["steps"]) == 2


def test_apply_setup_puts_adapy_concepts_on_the_mesh(mesh):
    from ada.fem.analysis import load_mesh

    a = load_mesh(mesh)
    summary = apply_setup(a, STATIC_AND_EIGEN)
    assert summary["steps"] == [{"name": "grav", "type": "static"}, {"name": "modes", "type": "eigenfrequency"}]
    assert summary["bcs"] == ["fix"]
    (grav, _modes) = a.fem.steps
    assert sorted(type(ld).__name__ for ld in grav.loads) == ["LoadGravity", "LoadPoint"]


def test_material_overrides(mesh):
    from ada.fem.analysis import load_mesh

    a = load_mesh(mesh)
    mats = [m for p in a.get_all_parts_in_assembly(include_self=True) for m in p.materials]
    name = mats[0].name
    summary = apply_setup(a, {**STATIC_AND_EIGEN, "materials": {name: {"E": 2.0e11}}})
    assert summary["materials"] == [name] and mats[0].model.E == pytest.approx(2.0e11)
    with pytest.raises(FeaAnalysisError, match="no material"):
        apply_setup(load_mesh(mesh), {**STATIC_AND_EIGEN, "materials": {"nope": {"E": 1.0}}})


@pytest.mark.parametrize(
    "fmt, expect",
    [
        ("abaqus", [".inp"]),
        ("code_aster", [".comm", ".med", ".export"]),
        ("calculix", [".inp"]),
    ],
)
def test_export_one_deck(mesh, tmp_path, fmt, expect):
    obj = FeaAnalysis.new("cantilever", "m.FEM", STATIC_AND_EIGEN, mesh)
    files = export_decks(obj, mesh, fmt, tmp_path / fmt)
    suffixes = {f.suffix.lower() for f in files}
    assert set(expect) <= suffixes, (fmt, sorted(f.name for f in files))


def test_export_sesam_writes_one_deck_per_analysis(mesh, tmp_path):
    obj = FeaAnalysis.new("cantilever", "m.FEM", STATIC_AND_EIGEN, mesh)
    files = export_decks(obj, mesh, "sesam", tmp_path / "sesam")
    by_folder = {}
    for f in files:
        by_folder.setdefault(f.parent.parent.name, set()).add(f.name)
    assert set(by_folder) == {"grav", "modes"}
    for names in by_folder.values():
        assert "sestra.inp" in names and any(n.upper().endswith("T1.FEM") for n in names)
    eig = next(f for f in files if f.name == "sestra.inp" and f.parent.parent.name == "modes").read_text()
    static = next(f for f in files if f.name == "sestra.inp" and f.parent.parent.name == "grav").read_text()
    assert eig != static


def test_sesam_writer_refuses_to_leave_a_step_out(mesh, tmp_path):
    from ada.fem.analysis import load_mesh
    from ada.fem.formats.sesam.write.write_steps import SesamStepsNotWritten

    a = load_mesh(mesh)
    apply_setup(a, STATIC_AND_EIGEN)
    with pytest.raises(SesamStepsNotWritten, match=r"modes \(eigenfrequency\)|modes"):
        a.to_fem("x", "sesam", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    # asked for, the omission is allowed (and reported, as before)
    a.to_fem(
        "y",
        "sesam",
        scratch_dir=tmp_path,
        overwrite=True,
        write_input_files_only=True,
        metadata={"sesam_omit_steps": True},
    )


def test_adafea_bundle_carries_the_bodies_and_welds_of_the_run():
    from ada.simulation.fea_object import (
        FeaAnalysis,
        FeaPartitionRef,
        build_adafea_bundle,
        unpack_adafea_bundle,
    )

    specs = b'{"plates": [], "solids": [], "welds": [{"name": "W"}]}'
    blobs = {"m/mesh.vol.bin": b"mesh", "p/specs.json": specs}
    obj = FeaAnalysis.new("joint", "m/mesh.vol.bin", {}, blobs["m/mesh.vol.bin"])
    obj.partition = FeaPartitionRef(specs_key="p/specs.json")
    back, files = unpack_adafea_bundle(build_adafea_bundle(obj, lambda k, _scope: blobs.get(k)), "joint.adafea")
    assert files[back.partition.specs_key] == specs
