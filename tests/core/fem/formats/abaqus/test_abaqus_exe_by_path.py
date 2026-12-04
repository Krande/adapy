"""Abaqus configured by path ([fea] fem_exe_paths), with no ``abaqus`` command on PATH."""

import json

import pytest


def test_the_release_is_looked_up_only_for_a_subroutine(monkeypatch, tmp_path):
    from ada.fem.formats.abaqus import execute

    def no_lookup():
        raise AssertionError("get_latest_version is for a user subroutine only")

    ran = {}

    class Fake(execute.AbaqusExecute):
        def run(self, exit_on_complete=True, run_cmd=None, bat_start_str=None):
            ran["ok"] = True

    monkeypatch.setattr(execute, "get_latest_version", no_lookup)
    monkeypatch.setattr(execute, "AbaqusExecute", Fake)
    execute.run_abaqus(tmp_path / "job.inp", execute=False)
    assert ran["ok"]


def test_get_latest_version_follows_the_configured_executable(monkeypatch, tmp_path):
    from ada.fem.formats.abaqus import execute

    exe = tmp_path / "EstProducts" / "2025" / "win_b64" / "code" / "bin" / "SMALauncher.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setenv("ADA_FEA_FEM_EXE_PATHS", json.dumps({"abaqus": str(exe)}))
    monkeypatch.setattr(execute.shutil, "which", lambda name: None)
    assert execute.get_latest_version() == "2025"


def test_nothing_configured_is_still_not_installed(monkeypatch):
    from ada.fem.exceptions import FEASolverNotInstalled
    from ada.fem.formats.abaqus import execute

    monkeypatch.delenv("ADA_FEA_FEM_EXE_PATHS", raising=False)
    monkeypatch.setattr(execute, "get_exe_path", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("x")))
    with pytest.raises(FEASolverNotInstalled, match="abaqus"):
        execute.get_latest_version()
