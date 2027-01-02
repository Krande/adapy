"""A run of Abaqus or OpenCourant that failed is raised as ``FEASolveFailed``, after the run and when its result is to be
reused.

Neither solver is needed: small stand-in programs are started by the executors in their place and write logs made up
for the test. The last line of a finished .sta is Abaqus' own (``files/fem_files/cantilever/abaqus``); the other texts
are the ones the checks look for, not verified against a run.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

import ada
from ada.fem import Bc, FemSet, Load, StepImplicitStatic
from ada.fem.exceptions.fea_execution import FEASolveFailed
from ada.fem.formats.execute import check_previous_run
from ada.fem.formats.general import FEATypes

not_on_macos = pytest.mark.skipif(
    sys.platform == "darwin", reason="running a solver locally is not implemented on macOS (run_macOS)"
)

COMPLETED = " THE ANALYSIS HAS COMPLETED SUCCESSFULLY\n"
NOT_COMPLETED = " THE ANALYSIS HAS NOT BEEN COMPLETED\n"
MSG_ERROR = (
    " ***WARNING: THE SYSTEM MATRIX HAS 1 NEGATIVE EIGENVALUE.\n\n"
    " ***ERROR: TOO MANY ATTEMPTS MADE FOR THIS INCREMENT\n           OF THE FIRST STEP\n\n MORE TEXT\n"
)

#: Writes the files of ``plan.json`` beside itself into the working folder, ``*`` being the job's name, and prints.
STAND_IN = """
import json, pathlib, sys
plan = json.loads((pathlib.Path(__file__).parent / (pathlib.Path(__file__).stem + ".json")).read_text())
job = next((a[4:] for a in sys.argv if a.startswith("job=")), "")
for name, text in plan["files"].items():
    pathlib.Path(name.replace("*", job)).write_text(text)
print(plan["prints"])
sys.exit(plan["exits"])
"""


@pytest.fixture
def stand_ins(tmp_path, monkeypatch):
    """``stand_ins(name, files, prints, exits)``: what the program ``name`` does from now on."""
    folder = tmp_path / "programs"
    folder.mkdir()
    paths: dict[str, str] = {}

    def plan(name, files=None, prints="", exits=0):
        (folder / f"{name}.json").write_text(json.dumps(dict(files=files or {}, prints=prints, exits=exits)))
        script = folder / f"{name}.py"
        script.write_text(STAND_IN)
        if sys.platform == "win32":
            exe = folder / f"{name}.bat"
            exe.write_text(f'@"{sys.executable}" "{script}" %*\n')
        else:
            exe = folder / f"{name}.sh"
            exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            exe.chmod(0o755)
        paths[name] = str(exe)
        monkeypatch.setenv("ADA_FEA_FEM_EXE_PATHS", json.dumps(paths))

    return plan


def _cantilever(force=-1000.0):
    bm = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300")
    p = ada.Part("P") / bm
    a = ada.Assembly("A") / p
    p.fem = bm.to_fem_obj(0.5, "line")
    nodes = sorted(p.fem.nodes, key=lambda n: n.p[0])
    p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [nodes[0]])), [1, 2, 3, 4, 5, 6]))
    step = a.fem.add_step(StepImplicitStatic("static"))
    step.add_load(Load("F", Load.TYPES.FORCE, force, dof=3, fem_set=p.fem.add_set(FemSet("tip", [nodes[-1]]))))
    return a


# ---- Abaqus ----------------------------------------------------------------------------------------------------


def _abaqus(tmp_path, **kwargs):
    kwargs = dict(execute=True, return_fea_results=False, overwrite=True) | kwargs
    return _cantilever().to_fem("m_0.5", "abaqus", scratch_dir=tmp_path, **kwargs)


ABAQUS_FAILURES = {
    "analysis": ({"*.odb": "part", "*.sta": NOT_COMPLETED, "*.msg": MSG_ERROR}, "", "m_0.5.msg", "TOO MANY ATTEMPTS"),
    "input": ({"*.odb": "part", "*.dat": " ***ERROR: NO SUCH SET\n"}, "", "m_0.5.dat", "NO SUCH SET"),
    "stopped": ({"*.odb": "part", "*.sta": " 1 1 1\n"}, "", "m_0.5.sta", "exit code 1"),
    "launcher": ({"*.odb": "part"}, "Abaqus/Analysis exited with errors", "run_log.txt", "exit code 1"),
}


@not_on_macos
@pytest.mark.parametrize("kind", ABAQUS_FAILURES)
def test_a_failed_abaqus_run_is_raised_with_its_log_file(stand_ins, tmp_path, kind):
    files, prints, log_file, message = ABAQUS_FAILURES[kind]
    stand_ins("abaqus", files, prints, exits=1)
    with pytest.raises(FEASolveFailed) as info:
        _abaqus(tmp_path)
    err = info.value
    assert (err.solver, err.code) == ("abaqus", "analysis_not_completed")
    assert pathlib.Path(err.file) == tmp_path / "m_0.5" / log_file
    assert message in err.message and log_file in str(err)
    assert "MORE TEXT" not in err.message

    # ... and its .odb is not read back as a result
    with pytest.raises(FEASolveFailed) as info:
        _abaqus(tmp_path, execute=False, overwrite=False, return_fea_results=True)
    assert pathlib.Path(info.value.file).name == log_file


@not_on_macos
@pytest.mark.parametrize(
    "files, prints",
    [
        ({"*.sta": "1 1 1\n" + COMPLETED, "*.msg": " ***WARNING: A WARNING\n", "*.dat": " ***WARNING: TWO\n"}, ""),
        ({"*.sta": NOT_COMPLETED + COMPLETED}, ""),
        ({}, "Abaqus JOB m_0.5 COMPLETED"),
    ],
    ids=["with warnings", "restarted", "said by the launcher only"],
)
def test_a_finished_abaqus_run_passes(stand_ins, tmp_path, files, prints):
    stand_ins("abaqus", {"*.odb": "whole", **files}, prints)
    assert _abaqus(tmp_path).executed is True
    assert (tmp_path / "m_0.5" / "m_0.5.odb").exists()
    check_previous_run("m_0.5", FEATypes.ABAQUS, tmp_path)


@not_on_macos
def test_the_word_of_an_earlier_abaqus_run_is_not_taken_for_this_one(stand_ins, tmp_path):
    """The deck run again by ``execute()``, and Abaqus stops before it writes a .sta of its own."""
    stand_ins("abaqus", {}, "no licence", exits=1)
    written = _abaqus(tmp_path, execute=False)
    (tmp_path / "m_0.5" / "m_0.5.sta").write_text(COMPLETED)
    (tmp_path / "m_0.5" / "m_0.5.log").write_text("Abaqus JOB m_0.5 COMPLETED")
    with pytest.raises(FEASolveFailed):
        written.execute()


def test_an_odb_with_no_log_beside_it_is_not_judged_and_one_without_a_verdict_is_unknown(tmp_path):
    folder = tmp_path / "m_0.5"
    folder.mkdir()
    (folder / "m_0.5.odb").touch()
    check_previous_run("m_0.5", FEATypes.ABAQUS, tmp_path)
    (folder / "m_0.5.dat").write_text("no error in here\n")
    with pytest.raises(FEASolveFailed) as info:
        check_previous_run("m_0.5", FEATypes.ABAQUS, tmp_path)
    assert info.value.code == "NO_STA" and info.value.verdict_unknown


# ---- OpenCourant -----------------------------------------------------------------------------------------------

GOOD_STARTER = "     0 ERROR(S)\n     NORMAL TERMINATION\n"
GOOD_ENGINE = "     NORMAL TERMINATION\n     TOTAL NUMBER OF CYCLES  :  10\n"


def _opencourant(tmp_path):
    from ada.fem.formats.opencourant.execute import run_opencourant

    folder = tmp_path / "m_0.5"
    folder.mkdir(exist_ok=True)
    (folder / "m_0.5_0000.rad").touch()
    return run_opencourant(folder / "m_0.5_0000.rad")


@pytest.mark.parametrize(
    "starter, engine, log_file, message",
    [
        (dict(prints="ERROR ID : 1\n     ERROR TERMINATION"), dict(prints=GOOD_ENGINE), "starter.log", "ERROR ID"),
        (dict(prints="", exits=2), dict(prints=GOOD_ENGINE), "starter.log", "exit code 2"),
        (dict(prints=GOOD_STARTER), dict(prints=" NC= 5"), "engine.log", "no NORMAL TERMINATION"),
        (dict(prints=GOOD_STARTER), dict(prints="     ERROR TERMINATION"), "engine.log", "ERROR TERMINATION"),
    ],
    ids=["starter error", "starter exit code", "engine stopped", "engine error"],
)
def test_a_failed_opencourant_run_is_raised_with_its_log_file(
    stand_ins, tmp_path, capfd, starter, engine, log_file, message
):
    folder = tmp_path / "m_0.5"
    folder.mkdir()
    (folder / "m_0.5.radanim").write_text("of an earlier run")
    (folder / "engine.log").write_text(GOOD_ENGINE)
    stand_ins("starter_linux64_gf", **starter)
    stand_ins("engine_linux64_gf", {"m_0.5A001": "a state"}, **engine)

    with pytest.raises(FEASolveFailed) as info:
        _opencourant(tmp_path)
    err = info.value
    assert err.solver == "opencourant" and pathlib.Path(err.file) == folder / log_file
    assert message in err.message and log_file in str(err)
    assert "Finished OpenCourant" not in capfd.readouterr().out
    assert not (folder / "m_0.5.radanim").exists()

    (folder / "m_0.5.radanim").write_text("made by hand from the states that are there")
    with pytest.raises(FEASolveFailed) as info:
        check_previous_run("m_0.5", FEATypes.OPENCOURANT, tmp_path)
    assert info.value.solver == "opencourant"


def test_a_finished_opencourant_run_is_packed_and_passes(stand_ins, tmp_path):
    stand_ins("starter_linux64_gf", prints=GOOD_STARTER)
    stand_ins("engine_linux64_gf", {"m_0.5A001": "a state"}, prints=GOOD_ENGINE)
    out = _opencourant(tmp_path)
    assert "NORMAL TERMINATION" in out.stdout
    assert (tmp_path / "m_0.5" / "m_0.5.radanim").exists()
    check_previous_run("m_0.5", FEATypes.OPENCOURANT, tmp_path)
    for log_file in ("starter.log", "engine.log"):
        (tmp_path / "m_0.5" / log_file).unlink()
    check_previous_run("m_0.5", FEATypes.OPENCOURANT, tmp_path)  # run elsewhere: nothing to judge it by


# ---- the saved output of any solver ----------------------------------------------------------------------------


@not_on_macos
def test_a_run_that_is_stopped_does_not_keep_the_output_of_the_run_before(tmp_path, monkeypatch):
    """CalculiX's verdict is its saved output. Stopped by the timeout, the run left the earlier one's "Job finished"
    beside a .frd of its own that holds a part of the results."""
    import subprocess

    from ada.fem.formats.calculix.execute import CalculixExecute

    folder = tmp_path / "m"
    folder.mkdir()
    (folder / "m.inp").touch()
    (folder / "run_log.txt").write_text("Job finished\n")

    def run(self, exit_on_complete=True):
        return self._run_local([sys.executable, "-c", "import time; time.sleep(60)"])

    monkeypatch.setattr(CalculixExecute, "run", run)
    with pytest.raises(subprocess.TimeoutExpired):
        CalculixExecute(folder / "m.inp", timeout=0.5).run()
    with pytest.raises(FEASolveFailed) as info:
        check_previous_run("m", FEATypes.CALCULIX, tmp_path)
    assert info.value.code == "no_job_finished" and not info.value.verdict_unknown
