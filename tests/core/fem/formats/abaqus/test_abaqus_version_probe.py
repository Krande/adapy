import pathlib
import stat
import sys

import pytest

from ada.fem.formats.abaqus.versions import get_abaqus_version

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="stub is a POSIX shell script")


def _stub(tmp_path: pathlib.Path, body: str) -> pathlib.Path:
    exe = tmp_path / "abaqus"
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


@posix_only
def test_probe_passes_the_release_argument(tmp_path):
    exe = _stub(
        tmp_path,
        'if [ "$1" = "information=release" ]; then echo "Abaqus 2024 RELr1 2024_06_12-04.13.10-1"; '
        "else echo \"missing argument: '$1'\" >&2; exit 3; fi",
    )
    assert get_abaqus_version(exe) == "2024 (RELr1 2024)"


@posix_only
def test_probe_failure_raises_with_stderr(tmp_path):
    exe = _stub(tmp_path, "echo boom >&2; exit 2")
    with pytest.raises(RuntimeError, match="boom"):
        get_abaqus_version(exe)


@posix_only
def test_probe_with_unparseable_output_raises(tmp_path):
    exe = _stub(tmp_path, "echo hello")
    with pytest.raises(RuntimeError, match="unparseable"):
        get_abaqus_version(exe)
