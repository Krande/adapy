"""``Assembly.to_fem`` never runs or returns an earlier model for the one it is called on.

The solver is a stand-in put in the place of the format's executor: it writes the solver's own files for a finished
run, and copies the deck it was given into the result, so a test can see which model was solved.
"""

from __future__ import annotations

import pathlib

import numpy as np
import pytest

import ada
from ada.fem import Bc, FemSet, Load, Mass, StepImplicitStatic
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.exceptions.fea_execution import FEASolveFailed
from ada.fem.formats import execute as execute_module
from ada.fem.formats.general import FEATypes
from ada.fem.formats.model_digest import RECORD_NAME, model_digest, read_record
from ada.fem.formats.utils import default_fem_inp_path, default_fem_res_path

FMT = FEATypes.CALCULIX


def _cantilever(length=1.0, force=-1000.0, section="IPE300"):
    bm = ada.Beam("bm", (0, 0, 0), (length, 0, 0), section)
    p = ada.Part("P") / bm
    a = ada.Assembly("A") / p
    p.fem = bm.to_fem_obj(length / 2, "line")
    nodes = sorted(p.fem.nodes, key=lambda n: n.p[0])
    p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [nodes[0]])), [1, 2, 3, 4, 5, 6]))
    step = a.fem.add_step(StepImplicitStatic("static"))
    step.add_load(Load("F", Load.TYPES.FORCE, force, dof=3, fem_set=p.fem.add_set(FemSet("tip", [nodes[-1]]))))
    return a


class Solver:
    def __init__(self):
        self.runs = 0
        self.finishes = True

    def __call__(self, inp_path, **kwargs):
        self.runs += 1
        inp_path = pathlib.Path(inp_path)
        inp_path.with_name("run_log.txt").write_text("Job finished\n" if self.finishes else "*ERROR in e_c3d: no\n")
        inp_path.with_name(inp_path.name[: -len(".inp")] + ".frd").write_text(inp_path.read_text())


@pytest.fixture
def solver(monkeypatch):
    stand_in = Solver()
    monkeypatch.setattr(execute_module, "get_fem_executable", lambda: {FMT: stand_in})
    # The results are not what is tested: the file a result was read from is
    monkeypatch.setattr(
        "ada.fem.formats.postprocess.postprocess", lambda path, fem_format=None: _Read(pathlib.Path(path).read_text())
    )
    return stand_in


@pytest.fixture
def warnings(monkeypatch):
    texts = []
    monkeypatch.setattr("ada.api.spatial.assembly.logger.warning", lambda text, *args, **kwargs: texts.append(text))
    return texts


class _Read:
    def __init__(self, text):
        self.text = text


def _files(folder: pathlib.Path) -> dict:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def _run(a, tmp_path, **kwargs):
    return a.to_fem("m", FMT, scratch_dir=tmp_path, **{"execute": True, **kwargs})


@pytest.mark.parametrize(
    "asked", [dict(return_fea_results=False), dict(write_input_files_only=True), dict()], ids=["run", "write", "read"]
)
def test_the_result_of_another_model_is_refused_and_kept(solver, tmp_path, asked):
    _run(_cantilever(1.0), tmp_path)
    before = _files(tmp_path / "m")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(_cantilever(9.0), tmp_path, **asked)
    assert solver.runs == 1
    assert _files(tmp_path / "m") == before


def test_with_overwrite_the_model_passed_in_is_written_and_solved(solver, tmp_path):
    old = _run(_cantilever(1.0), tmp_path)
    new = _run(_cantilever(9.0), tmp_path, overwrite=True)
    assert solver.runs == 2
    assert new.text != old.text
    _run(_cantilever(9.0), tmp_path / "alone")
    nodes = [default_fem_inp_path("m", d)[FMT].read_text().split("*NODE")[1] for d in (tmp_path, tmp_path / "alone")]
    assert nodes[0] == nodes[1]


@pytest.mark.parametrize("execute", [True, False])
def test_the_result_of_the_same_model_is_read_without_solving(solver, tmp_path, execute, warnings):
    """Also when the model is built again, as it is by the next run of a script."""
    first = _run(_cantilever(), tmp_path)
    again = _run(_cantilever(), tmp_path, execute=execute)
    assert again.text == first.text and again.executed is True
    assert solver.runs == 1
    assert not [text for text in warnings if "may be of another one" in text]


def test_a_failed_run_is_written_and_run_again_also_without_reading_results(solver, tmp_path):
    solver.finishes = False
    _run(_cantilever(1.0), tmp_path, return_fea_results=False)
    solver.finishes = True
    _run(_cantilever(9.0), tmp_path, return_fea_results=False)
    assert solver.runs == 2
    _run(_cantilever(9.0), tmp_path)  # read: the result is the second model's
    assert solver.runs == 2


def test_a_result_whose_run_left_no_word_is_not_overwritten_unasked(solver, tmp_path):
    _run(_cantilever(), tmp_path)
    (tmp_path / "m" / "run_log.txt").unlink()
    before = _files(tmp_path / "m")
    with pytest.raises(FileExistsError, match="overwrite=True"):
        _run(_cantilever(), tmp_path)
    with pytest.raises(FEASolveFailed):
        _run(_cantilever(), tmp_path, execute=False)
    assert _files(tmp_path / "m") == before


def test_a_result_with_no_record_of_its_model_is_read_with_a_warning(solver, tmp_path, warnings):
    _run(_cantilever(), tmp_path)
    (tmp_path / "m" / RECORD_NAME).unlink()
    assert _run(_cantilever(), tmp_path).executed is True
    assert [text for text in warnings if "may be of another one" in text]
    assert solver.runs == 1


def test_execute_refuses_a_deck_that_was_replaced(solver, tmp_path):
    first = _run(_cantilever(1.0), tmp_path, execute=False)
    _run(_cantilever(9.0), tmp_path, execute=False, overwrite=True)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        first.execute()
    assert solver.runs == 0


def test_a_deck_that_is_only_written_has_no_record_beside_it(tmp_path):
    _cantilever().to_fem("m", FMT, scratch_dir=tmp_path, write_input_files_only=True)
    assert not (tmp_path / "m" / RECORD_NAME).exists()


# ---- the digest ------------------------------------------------------------------------------------------------


def _moved_node(a):
    next(iter(a.get_part("P").fem.nodes)).p = (0.0, 0.0, 1e-6)


def _other_material(a):
    a.get_part("P").fem.sections[0].material.model.E *= 1.01


def _other_support(a):
    a.get_part("P").fem.bcs[0]._dofs = [1, 2, 3]


def _other_tip(a):
    fem = a.get_part("P").fem
    a.fem.steps[0].loads[0].fem_set = fem.nsets["root"]


def _nonlinear(a):
    a.fem.steps[0]._nl_geom = True


def _other_elements(a):
    a.get_part("P").fem.sections[0].theory = "truss"


@pytest.mark.parametrize(
    "change", [_moved_node, _other_material, _other_support, _other_tip, _nonlinear, _other_elements]
)
def test_a_change_of_what_is_solved_changes_the_digest(change):
    a = _cantilever()
    change(a)
    assert model_digest(a) != model_digest(_cantilever())


def test_the_digest_sees_the_load_the_section_and_the_writing_options():
    digests = [
        model_digest(_cantilever()),
        model_digest(_cantilever(force=-2000.0)),
        model_digest(_cantilever(section="IPE200")),
        model_digest(_cantilever(), metadata={"some_option": 1}),
    ]
    assert len(set(digests)) == len(digests)


@pytest.mark.parametrize("fem_format", ["calculix", "code_aster", "sesam", "usfos", "abaqus"])
def test_the_digest_is_the_same_as_arrays_and_after_writing(tmp_path, fem_format):
    """The writers shorten names and merge sections in the model itself: that is the same model."""
    from ada.api.mesh.containers import to_array_backed

    expected = model_digest(_cantilever())
    a = _cantilever()
    to_array_backed(a.get_part("P").fem)
    assert model_digest(a) == expected
    a.to_fem("m", fem_format, scratch_dir=tmp_path)
    assert model_digest(a) == expected


def test_a_model_the_abaqus_writer_changed_is_known_before_and_after(tmp_path):
    """Its writer replaces the beam's end offset by a constraint in the model itself: the same object, and the model
    built again as the next run of a script does, are both the model of the result."""

    def offset_beam():
        a = _cantilever()
        fem = a.get_part("P").fem
        el = next(iter(fem.elements.lines))
        el.eccentricity = Eccentricity(end1=EccPoint(el.nodes[0], np.array([0.0, 0.0, 0.1])))
        return a

    a = offset_beam()
    a.to_fem("m", "abaqus", scratch_dir=tmp_path)
    assert model_digest(a) != model_digest(offset_beam())
    record = read_record(tmp_path / "m", FEATypes.ABAQUS)
    options = dict(metadata=None, formulations=None, fem_converter="default", model_data_only=False)
    assert record == {model_digest(a, **options), model_digest(offset_beam(), **options)}


@pytest.mark.parametrize("as_arrays", [False, True])
def test_the_digest_sees_the_value_of_a_mass(as_arrays):
    from ada.api.mesh.containers import to_array_backed

    digests = []
    for mass in (10.0, 20.0, 20.0):
        a = _cantilever()
        fem = a.get_part("P").fem
        fem.add_mass(Mass("tip_mass", fem.nsets["tip"], mass))
        if as_arrays:
            to_array_backed(fem)
        digests.append(model_digest(a))
    assert digests[0] != digests[1] == digests[2]


# ---- names with a dot ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["m_0.5", "m", "a.b.c"])
def test_the_files_of_an_analysis_keep_its_whole_name(name, tmp_path):
    inp = {k.value: p.name for k, p in default_fem_inp_path(name, tmp_path).items()}
    res = {k.value: p.name for k, p in default_fem_res_path(name, tmp_path).items()}
    assert inp == {
        "code_aster": f"{name}.export",
        "abaqus": f"{name}.inp",
        "calculix": f"{name}.inp",
        "sesam": f"{name}T1.FEM",
        "usfos": f"{name}.raf",
        "opencourant": f"{name}_0000.rad",
    }
    assert res == {
        "code_aster": f"{name}.rmed",
        "abaqus": f"{name}.odb",
        "calculix": f"{name}.frd",
        "sesam": f"{name}R1.SIN",
        "xdmf": f"{name}.xdmf",
        "opencourant": f"{name}.radanim",
    }


@pytest.mark.parametrize("fem_format", ["calculix", "abaqus", "sesam"])
def test_the_deck_of_a_name_with_a_dot_is_where_the_executor_looks(tmp_path, fem_format):
    _cantilever().to_fem("m_0.5", fem_format, scratch_dir=tmp_path)
    assert default_fem_inp_path("m_0.5", tmp_path)[FEATypes.from_str(fem_format)].is_file()


def test_every_code_aster_file_of_a_name_with_a_dot_has_the_whole_name(tmp_path):
    _cantilever().to_fem("m_0.5", "code_aster", scratch_dir=tmp_path)
    names = {p.name for p in (tmp_path / "m_0.5").iterdir()} - {RECORD_NAME}
    assert {"m_0.5.comm", "m_0.5.med", "m_0.5.adapy_fem.json", "m_0.5.name_map.json"} <= names
    assert all(n.startswith("m_0.5.") for n in names), names


def test_a_running_analysis_of_a_name_with_a_dot_is_not_overwritten(tmp_path):
    (tmp_path / "m_0.5").mkdir()
    (tmp_path / "m_0.5" / "m_0.5.lck").touch()
    with pytest.raises(IOError, match="analysis is running"):
        _cantilever().to_fem("m_0.5", "abaqus", scratch_dir=tmp_path, overwrite=True)
