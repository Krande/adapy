"""The arguments reach an Abaqus launcher that is a batch file, in a folder with a space in its name.

On Windows the launcher is a real batch file, elsewhere an executable script of the same name.
"""

import pathlib
import sys

import pytest

from ada.fem.formats.abaqus.licensing import abaqus_token_status
from ada.fem.formats.abaqus.versions import get_abaqus_version


def _launcher(folder: pathlib.Path, output: str) -> pathlib.Path:
    """A launcher that writes its arguments to ``arguments.txt`` beside itself and prints ``output``."""
    folder.mkdir()
    exe = folder / "abaqus.bat"
    if sys.platform == "win32":
        exe.write_text(f'@echo off\n>"%~dp0arguments.txt" echo %*\necho {output}\n')
    else:
        exe.write_text(f'#!/bin/sh\necho "$*" > "$(dirname "$0")/arguments.txt"\necho \'{output}\'\n')
        exe.chmod(0o755)
    return exe


@pytest.fixture
def folder(tmp_path) -> pathlib.Path:
    return tmp_path / "with space"


def test_the_version_probe_passes_its_argument(folder):
    exe = _launcher(folder, "Abaqus 2024 RELr1 2024_06_12-04.13.10-1")
    assert get_abaqus_version(exe) == "2024 (RELr1 2024)"
    assert (folder / "arguments.txt").read_text().strip() == "information=release"


def test_the_license_query_passes_its_arguments(folder, monkeypatch):
    exe = _launcher(folder, "Users of abaqus:  (Total of 10 licenses issued;  Total of 4 licenses in use)")
    monkeypatch.setattr("ada.fem.formats.utils.get_exe_path", lambda *_: exe)
    tokens = abaqus_token_status()
    assert (folder / "arguments.txt").read_text().strip() == "licensing ru"
    assert (tokens.issued, tokens.in_use) == (10, 4)
