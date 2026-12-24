"""A SAT record is split into its tokens when they are asked for, and only the recently used stay split.

None of it may show: a record gives the same tokens whenever it is asked. They are a tuple, so nobody can change them
where they would be dropped unseen; tokens assigned to a record stay.
"""

from __future__ import annotations

import gc
import weakref

import pytest

import ada
from ada.cadit.sat import store as sat_store
from ada.cadit.sat.read.sat_entities import AcisRecord, normalize_entity_block
from ada.cadit.sat.store import SatReaderFactory, SatStore

N = 200


def _text(i: int) -> str:
    return f"-{i} point $-1 -1 -1 $-1 {i} {i}.5 0 #\n"


@pytest.fixture
def store(monkeypatch) -> SatStore:
    monkeypatch.setattr(sat_store, "MAX_SPLIT_RECORDS", 8)
    st = SatStore()
    for i in range(N):
        st.add(_text(i))
    return st


def _split(st: SatStore) -> int:
    return sum(r._chunks is not None for r in st.iter())


def _read_all(st: SatStore) -> None:
    for r in st.iter():
        assert r.chunks[0] == f"-{r.index}"


def test_nothing_is_split_before_it_is_asked_for(store):
    assert _split(store) == 0
    assert (store.get("$3").type, store.get(3).index, store.get(3).get_as_string()) == ("point", 3, _text(3))
    assert _split(store) == 0


def test_only_the_recent_stay_split_and_the_rest_read_the_same_again(store):
    expected = {i: tuple(normalize_entity_block(_text(i).split())) for i in range(N)}
    for _ in range(3):
        assert {r.index: r.chunks for r in store.iter()} == expected
        assert 0 < _split(store) <= 8


def test_tokens_a_caller_holds_stay_what_they_were(store):
    held = {r.index: r.chunks for r in store.iter()}
    _read_all(store)
    assert all(store.get(i).chunks == chunks for i, chunks in held.items())
    with pytest.raises(TypeError):
        held[5][6] = "99"


@pytest.mark.parametrize("read_before", [False, True])
def test_a_changed_record_stays_changed(store, read_before):
    record = store.get(5)
    if read_before:  # so that it is among the records asked to let go
        assert record.chunks[6] == "5"
    record.chunks = [*record.chunks[:6], "99", *record.chunks[7:]]
    store.get(7).chunks = ["-7", "other", "$-1"]
    for _ in range(3):
        _read_all(store)
    assert store.get(5).chunks == ("-5", "point", "$-1", "-1", "-1", "$-1", "99", "5.5", "0", "#")
    assert store.get(7).chunks == ("-7", "other", "$-1")
    assert store.get(5).get_as_string() == _text(5)


def test_a_name_is_found_without_splitting_the_record(store):
    store.add("-900 string_attrib-name_attrib-gen-attrib $-1 -1 $-1 $-1 $1 4 NAME @9 FACE00001 #")
    store.add("-901 face $900 -1 -1 $-1 $-1 $-1 $-1 $-1 $-1 forward #")
    face = store.get(901)
    assert face.get_name() == "FACE00001"
    assert face._chunks is None
    assert face.name_ref == face.chunks[2] == face.name_ref
    face.chunks = ["-901", "face", "$-1"]
    assert face.get_name() == ""


def test_a_record_of_no_store():
    record = AcisRecord.from_string(_text(1))
    assert record.chunks is record.chunks
    assert record == AcisRecord.from_string(_text(1)) != AcisRecord.from_string(_text(2))
    built = AcisRecord("point", ["-1", "point", "$-1"], 1, None)
    assert built.chunks == ("-1", "point", "$-1")


def _sat_file(tmp_path):
    from ada.cadit.gxml.write.write_gnx import unpack_gnx_for_reader

    plates = [ada.Plate(f"pl{i}", [(i, 0), (i + 1, 0), (i + 1, 3), (i, 3)], 0.02) for i in range(12)]
    gnx = (ada.Assembly("a") / (ada.Part("P") / plates)).to_gnx(tmp_path / "m.gnx")
    return gnx, unpack_gnx_for_reader(gnx, tmp_path).with_suffix(".sat")


def test_faces_read_the_same_with_hardly_any_record_kept(tmp_path, monkeypatch):
    _, sat = _sat_file(tmp_path)
    expected = [(name, [tuple(p) for p in pts]) for name, pts, _ in SatReaderFactory(sat).iter_flat_plates()]
    assert len(expected) == 12
    monkeypatch.setattr(sat_store, "MAX_SPLIT_RECORDS", 1)
    again = [(name, [tuple(p) for p in pts]) for name, pts, _ in SatReaderFactory(sat).iter_flat_plates()]
    assert again == expected


def test_flat_and_curved_read_together_are_what_each_reads_alone(example_files):
    sat = example_files / "sat_files" / "curved_plate.sat"
    flat, curved = SatReaderFactory(sat).read_flat_and_curved()
    no_id = lambda geom: repr(geom.geometry)  # noqa: E731 - ids are made up per read
    assert repr(flat) == repr(list(SatReaderFactory(sat).iter_flat_plates()))
    alone = dict(SatReaderFactory(sat).iter_curved_face())
    assert curved and {n: no_id(g) for n, g in curved.items()} == {n: no_id(g) for n, g in alone.items()}


def test_a_released_factory_reads_the_file_again(tmp_path):
    _, sat = _sat_file(tmp_path)
    factory = SatReaderFactory(sat)
    before = [r.get_as_string() for r in factory.iter_records()]
    factory.release()
    assert factory.sat_stores == []
    assert [r.get_as_string() for r in factory.iter_records()] == before


def test_the_records_are_gone_when_the_model_is_read(tmp_path, monkeypatch):
    """By reference counting alone: a full pass of the garbage collector may come only after the export."""
    gnx, _ = _sat_file(tmp_path)
    stores = []
    init = SatStore.__init__

    def watched(self):
        init(self)
        stores.append(weakref.ref(self))

    monkeypatch.setattr(SatStore, "__init__", watched)
    gc.disable()
    try:
        a = ada.from_gnx(gnx, build_topology_store=True)
        assert stores and all(ref() is None for ref in stores)
    finally:
        gc.enable()
    assert len(list(a.get_all_physical_objects(by_type=ada.Plate))) == 12
