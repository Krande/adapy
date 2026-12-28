"""A stored STEP file that names a writer known to leave files without readable solids is not used, unless its record
says that the writer had passed the check. Read from its first bytes, stored plain or gzipped."""

from __future__ import annotations

import asyncio
import gzip

import pytest

from ada.comms.rest import step_result_check as check
from ada.comms.rest.config import LocalConfig
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage

KEY = "_derived/models/a.ifc.step"
BODY = b"FILE_NAME('','',(''),(''),'','','');\nFILE_SCHEMA(('AP242'));\nENDSEC;\nDATA;\n" + b"#1=X();\n" * 5000
NATIVE = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('adacpp native STEP->STEP'),'2;1');\n" + BODY
PATCHED = NATIVE.replace(b"STEP->STEP')", b"STEP->STEP','Source: a','Hit: b')")
OTHER = NATIVE.replace(b"adacpp native STEP->STEP", b"Open CASCADE Model")
# The name of the writer somewhere else in the file says nothing of who wrote it
QUOTED = OTHER.replace(b"#1=X();", b"#1=X('adacpp native STEP->STEP');", 1)


@pytest.mark.parametrize("stored", [lambda b: b, gzip.compress], ids=["plain", "gzip"])
@pytest.mark.parametrize(
    ("data", "fault"),
    [(NATIVE, check.REASON), (PATCHED, check.REASON), (OTHER, None), (QUOTED, None), (b"", None), (b"\x1f\x8b", None)],
    ids=["native", "native, description added to", "other", "quoted", "empty", "broken"],
)
def test_the_first_bytes_tell(stored, data, fault):
    raw = stored(data)[: check.HEAD_BYTES]
    assert check.step_result_fault(KEY, raw) == fault


@pytest.mark.parametrize(
    ("key", "record", "fault"),
    [
        (KEY, None, check.REASON),
        (KEY, {}, check.REASON),
        (KEY, {check.CHECKED_KEY: "yes"}, check.REASON),
        (KEY, {check.CHECKED_KEY: True}, None),
        ("_derived/a.xml.STP", None, check.REASON),
        ("_derived/a.step.ifc", None, None),
    ],
)
def test_the_record_vouches_and_other_formats_are_left_alone(key, record, fault):
    assert check.step_result_fault(key, NATIVE, record) == fault


def test_what_the_worker_made_itself_is_vouched_for():
    entry = check.record_entry(KEY, NATIVE)
    assert check.step_result_fault(KEY, NATIVE, entry) is None
    assert check.record_entry(KEY, OTHER) == check.record_entry("a.glb", NATIVE) == {}


@pytest.mark.parametrize("encoding", [None, "gzip"])
def test_one_small_read_and_only_where_it_is_needed(tmp_path, monkeypatch, encoding):
    storage = Storage._from_config("local", None, LocalConfig(path=str(tmp_path), prefix=""))
    scope = Scope(kind="shared")
    reads = []
    real = storage.get_range

    async def get_range(scope, key, start, length):
        reads.append((key, length))
        return await real(scope, key, start, length)

    monkeypatch.setattr(storage, "get_range", get_range)

    async def run():
        await storage.put_bytes(scope, KEY, NATIVE, content_encoding=encoding)
        await storage.put_bytes(scope, "small.step", NATIVE[:100], content_encoding=encoding)
        assert await check.stored_step_fault(storage, scope, KEY) == check.REASON
        assert await check.stored_step_fault(storage, scope, "small.step") == check.REASON
        assert await check.stored_step_fault(storage, scope, KEY, {check.CHECKED_KEY: True}) is None
        assert await check.stored_step_fault(storage, scope, "a.glb") is None

    asyncio.run(run())
    assert reads == [(KEY, check.HEAD_BYTES), ("small.step", check.HEAD_BYTES)]


def test_adapys_own_writers_do_not_name_it(tmp_path):
    ada = pytest.importorskip("ada")
    pytest.importorskip("adacpp")

    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    for writer in ("occ", "stream"):
        model.to_stp(tmp_path / "a.stp", writer=writer)
        assert not check.names_native_writer((tmp_path / "a.stp").read_bytes()), writer
