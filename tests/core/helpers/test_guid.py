import os
import pathlib
import subprocess
import sys

import pytest

import ada
from ada.core.guid import chars, compress, create_guid, expand, get_guid, new

HEX_AND_COMPRESSED = [
    ("00000000000000000000000000000000", "0000000000000000000000"),
    ("ffffffffffffffffffffffffffffffff", "3$$$$$$$$$$$$$$$$$$$$$"),
    ("0123456789abcdef0123456789abcdef", "018qLdYQlDxm4ZHMU9gytl"),
    ("fedcba98765432100123456789abcdef", "3_tBgOTbGo404ZHMU9gytl"),
    ("00000000000000000000000000000001", "0000000000000000000001"),
    ("80000000000000000000000000000000", "2000000000000000000000"),
]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("abc", "2G0L2OFD9FiDQMFtqeuNzo"),
        (b"abc", "2G0L2OFD9FiDQMFtqeuNzo"),
        ("", "3K7OpPZm2o1Ec02PZi_49_"),
        ("beam-1", "0bNlBkRVFt4GuNKu5j_P7E"),
        ("Bjælke Ø12 梁", "2EXFXDbbMPoA58kje8Wd0m"),
        ("Bjælke Ø12 梁".encode(), "2EXFXDbbMPoA58kje8Wd0m"),
        (b"\x00\xff\x10", "187aLHx0EQhQTWa1prAnaN"),
    ],
)
def test_named_guid_is_fixed(name, expected):
    assert create_guid(name) == expected
    assert get_guid(name) == expected


@pytest.mark.parametrize("hex_digits, compressed", HEX_AND_COMPRESSED)
def test_compress_and_expand_fixed_values(hex_digits, compressed):
    assert compress(hex_digits) == compressed
    assert expand(compressed) == hex_digits


@pytest.mark.parametrize("hex_digits", ["", "00", "0" * 30, "0" * 34, "0" * 30 + "zz"])
def test_compress_rejects_anything_but_32_hex_digits(hex_digits):
    with pytest.raises(ValueError):
        compress(hex_digits)


@pytest.mark.parametrize("create", [create_guid, get_guid, new])
def test_random_guids_are_unique_and_well_formed(create):
    guids = [create() for _ in range(2000)]

    assert len(set(guids)) == len(guids)
    for guid in guids:
        assert len(guid) == 22
        assert set(guid) <= set(chars)
        assert compress(expand(guid)) == guid


def test_import_creates_no_random_guid():
    """In a new process, as this one has imported ada already."""
    code = """
import uuid

calls = []
uuid4 = uuid.uuid4
uuid.uuid4 = lambda: calls.append(1) or uuid4()

import ada.core.guid

print("calls at import:", len(calls))
ada.core.guid.create_guid()
print("calls after one guid:", len(calls))
"""
    # The new process does not get pytest's ``pythonpath``: give it the tree of the ada imported here.
    src_dir = str(pathlib.Path(ada.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [src_dir, os.environ.get("PYTHONPATH", "")] if p)}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2:] == ["calls at import: 0", "calls after one guid: 1"]
