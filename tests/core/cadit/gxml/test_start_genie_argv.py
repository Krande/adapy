import pathlib
import subprocess

import pytest

from ada.cadit.gxml import utils


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake(args, *a, **kw):
        seen.append((args, kw))

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(subprocess, "Popen", fake)
    monkeypatch.setattr(utils, "get_genie_default_exe_path", lambda: pathlib.Path("/opt/My Genie/Genie.exe"))
    return seen


def _start(tmp_path, **kw):
    xml_dir = tmp_path / "a b & c"
    xml_dir.mkdir()
    xml = xml_dir / "model.xml"
    xml.write_text("<x/>")
    ws = tmp_path / "work & space"
    utils.start_genie(xml, workspace_path=ws, **kw)
    return xml_dir


def test_start_genie_blocking_uses_argv_without_shell(tmp_path, calls):
    xml_dir = _start(tmp_path)
    ((args, kw),) = calls
    assert isinstance(args, list)
    assert kw.get("shell") is not True
    assert args[0] == str(pathlib.Path("/opt/My Genie/Genie.exe"))
    assert args[1] == (tmp_path / "work & space").absolute().as_posix()
    assert args[2:4] == ["/new", "/javascript_execution_policy=unsafe"]
    assert args[4] == f"/com={(xml_dir / 'startup.js').resolve().as_posix()}"
    assert "/exit" not in args


def test_start_genie_external_with_exit(tmp_path, monkeypatch, calls):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    _start(tmp_path, run_externally=True, exit_on_finish=True)
    ((args, kw),) = calls
    assert not ran
    assert isinstance(args, list) and kw.get("shell") is not True
    assert args[-1] == "/exit"
