"""The recorded way of a small file through the service is still the way it takes."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

import pytest

pytest.importorskip("fastapi")

from .file_to_screen_recording import RECORDING, record  # noqa: E402

#: Sizes may differ by this much: another version of a library writes a slightly different file.
MARGIN = 0.25

AGAIN = "If the change is meant, record again (record_file_to_screen.py says how) and read the page's texts."


def differences(old, new, at="") -> list[str]:
    """What differs between two recordings, each with its place in them."""
    place = at.lstrip(".")
    if at.endswith(".size") and _is_number(old) and _is_number(new):
        same = abs(new - old) <= MARGIN * abs(old)
    elif type(old) is not type(new):  # True == 1
        same = False
    elif isinstance(old, dict):
        found = []
        for key in {**old, **new}:
            if key not in new:
                found.append(f"{place}.{key}: was {old[key]!r}, is missing".lstrip("."))
            elif key not in old:
                found.append(f"{place}.{key}: was missing, is {new[key]!r}".lstrip("."))
            else:
                found += differences(old[key], new[key], f"{at}.{key}")
        return found
    elif isinstance(old, list) and len(old) == len(new):
        return [d for i, pair in enumerate(zip(old, new)) for d in differences(*pair, f"{at}[{i}]")]
    else:
        same = old == new or at == ".adapy_version"
    return [] if same else [f"{place}: was {old!r}, is {new!r}"]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def test_a_new_recording_has_the_same_steps_formats_and_keys():
    found = differences(json.loads(RECORDING.read_text(encoding="utf-8")), record())
    assert not found, "\n" + "\n".join([*found, AGAIN])


def test_only_the_version_and_small_changes_of_a_size_are_let_through():
    old = {"adapy_version": "1", "steps": [{"key": "a.glb", "size": 100}]}
    assert not differences(old, {"adapy_version": "2", "steps": [{"key": "a.glb", "size": 125}]})
    assert differences(old, {"adapy_version": "1", "steps": [{"key": "b.glb", "size": 126}]}) == [
        "steps[0].key: was 'a.glb', is 'b.glb'",
        "steps[0].size: was 100, is 126",
    ]
    assert differences(old, {"adapy_version": "1", "steps": []})


@pytest.mark.parametrize(
    "old, new, found",
    [
        ({"size": 1}, {"size": True}, "size: was 1, is True"),
        ({"size": 100}, {"size": "100"}, "size: was 100, is '100'"),
        ({"valid": True}, {"valid": 1}, "valid: was True, is 1"),
        ({"reason": None}, {}, "reason: was None, is missing"),
        ({}, {"reason": None}, "reason: was missing, is None"),
        ({"steps": [{"size": 1}]}, {"steps": [{}]}, "steps[0].size: was 1, is missing"),
        ({"adapy_version": "1"}, {}, "adapy_version: was '1', is missing"),
    ],
)
def test_another_type_and_a_missing_or_added_key_are_named(old, new, found):
    assert differences(old, new) == [found]


def test_no_folder_is_made_when_the_environment_names_one(monkeypatch, tmp_path):
    made = []
    mkdtemp = tempfile.mkdtemp

    def spy(suffix=None, prefix=None, dir=None):
        made.append(prefix)
        return mkdtemp(suffix, prefix, dir)

    monkeypatch.setenv("ADA_VIEWER_LOCAL_PATH", str(tmp_path))
    monkeypatch.setattr(tempfile, "mkdtemp", spy)
    record()
    assert "ada-recording-" in made  # its own, which it removes
    assert "ada-test-storage-" not in made


def test_a_folder_made_for_the_import_lives_as_long_as_the_process(tmp_path):
    code = """
import os, pathlib
from tests.comms.rest.file_to_screen_recording import record
record()
folder = pathlib.Path(os.environ["ADA_VIEWER_LOCAL_PATH"])
print([p == folder for p in folder.parent.glob("ada-test-storage-*")])
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ADA_VIEWER_")}
    env |= dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(tmp_path))
    env["PYTHONPATH"] = os.pathsep.join([str(pathlib.Path(__file__).resolve().parents[3]), *filter(None, sys.path)])
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split("\n")[-2] == "[True]"
    assert not list(tmp_path.glob("ada-test-storage-*"))
