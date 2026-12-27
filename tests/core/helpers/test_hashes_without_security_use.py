"""Ids made with MD5 or SHA-1 don't need a Python that allows those for security.

Where OpenSSL runs in FIPS mode, ``hashlib.md5()`` and ``hashlib.sha1()`` raise ``ValueError`` unless they are
called with ``usedforsecurity=False``. The flag doesn't change a digest, so the ids are the ones stated here.
"""

import hashlib

import pytest

from ada.comms.rest.search_export import _node_id_for_full_name
from ada.core.guid import get_guid
from ada.fem.formats.code_aster.write.name_map import _short_id


@pytest.fixture
def only_without_security_use(monkeypatch):
    def refuse_unless_flagged(name):
        original = getattr(hashlib, name)

        def replacement(*args, usedforsecurity=True, **kwargs):
            if usedforsecurity:
                raise ValueError(f"{name} is disabled for security use")
            return original(*args, usedforsecurity=False, **kwargs)

        monkeypatch.setattr(hashlib, name, replacement)

    refuse_unless_flagged("md5")
    refuse_unless_flagged("sha1")


@pytest.mark.parametrize(
    "make_id, name, expected",
    [
        (get_guid, "beam-1", "0bNlBkRVFt4GuNKu5j_P7E"),
        (_short_id, "a-long-element-set-name-1", "g_7961dd480c88"),
        (_node_id_for_full_name, "/site/part/beam-1", "fn-9e2cfdbec15a142a4d4f"),
    ],
)
def test_an_id_is_made_and_unchanged(only_without_security_use, make_id, name, expected):
    with pytest.raises(ValueError):
        hashlib.md5(b"")
    with pytest.raises(ValueError):
        hashlib.sha1(b"")
    assert make_id(name) == expected
