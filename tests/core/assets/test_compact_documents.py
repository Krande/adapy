"""The readers that take a stored document piece by piece say what the ones that parse it whole say,
about good documents and bad ones, wherever the pieces are cut."""

import gzip
import json
import random
from array import array

import pytest

from ada.assets import compact
from ada.assets.compact import DocumentTooLarge, HashIndex, JsonMemberReader
from ada.assets.projection import (
    HierarchyError,
    HierarchyMemory,
    HierarchyReader,
    build_hierarchy,
    parse_hierarchy,
)

LABELS = ["plain", 'quo"ted \\ back', "ø\U0001f600", "a],[b", "line\nbreak", "", "}{", "\ud800"]


def _document(n: int, **dumps) -> bytes:
    nodes = [
        {"id": f"n{i}ø", "parent": f"n{i // 3}ø" if i else None, "label": LABELS[i % len(LABELS)], "kind": "x"}
        for i in range(n)
    ]
    slice_ = build_hierarchy(provider="maker", collection="c", produced_at="t", nodes=nodes, view={"root_kinds": ["x"]})
    return json.dumps(json.loads(slice_.to_json()), **dumps).encode()


def _pieces(data: bytes, size: int):
    return [data[at : at + size] for at in range(0, len(data), size)]


def _read(reader, data: bytes, size: int = 1000):
    try:
        for piece in _pieces(data, size):
            reader.feed(piece)
        return reader.finish()
    finally:
        reader.close()


@pytest.mark.parametrize("size", [1, 7, 1000, 10**6])
@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("dumps", [{}, {"indent": 2}, {"separators": (",", ":"), "ensure_ascii": False}])
def test_a_hierarchy_read_in_pieces_is_the_one_read_whole(monkeypatch, size, packed, dumps):
    monkeypatch.setattr(compact, "_WINDOW", 64)
    if "ensure_ascii" in dumps:
        monkeypatch.setitem(globals(), "LABELS", LABELS[:-1])  # a lone surrogate has no UTF-8
    raw = _document(60, **dumps)
    whole = parse_hierarchy(raw)
    read = _read(HierarchyReader(), gzip.compress(raw) if packed else raw, size)
    assert tuple(read.rows) == whole.rows
    for name in ("schema", "provider", "collection", "root", "depth", "produced_at", "cols", "view"):
        assert getattr(read, name) == getattr(whole, name)
    assert read.rows[-1] == whole.rows[-1] and read.rows[2:4] == whole.rows[2:4]


def test_a_hierarchy_whose_header_follows_its_rows_is_read_and_indexed():
    doc = json.loads(_document(20))
    rows_first = json.dumps({"rows": doc.pop("rows"), **doc}).encode()
    said = []
    for data in (rows_first, _document(20)):
        reader = HierarchyReader()
        reader.feed(data)
        said.append((tuple(reader.finish().rows), reader.ids, reader.ups, reader.tops))
    assert said[0] == said[1]


def _broken() -> dict[str, bytes]:
    good = json.loads(_document(5))
    text = json.dumps(good).encode()
    return {
        "empty": b"",
        "not json": b"nope",
        "an array": b"[]",
        "cut off in a row": text[: text.index(b"n3") + 1],
        "cut off at the end": text[:-1],
        "more after it": text + b"x",
        "other schema": json.dumps({**good, "schema": "other@1"}).encode(),
        "no columns": json.dumps({k: v for k, v in good.items() if k != "cols"}).encode(),
        "no rows": json.dumps({k: v for k, v in good.items() if k != "rows"}).encode(),
        "a short row": json.dumps({**good, "rows": [*good["rows"], ["x"]]}).encode(),
        "no parent column": json.dumps({**good, "cols": ["id", "up", *good["cols"][2:]]}).encode(),
    }


@pytest.mark.parametrize("what", sorted(_broken()))
def test_a_broken_hierarchy_is_refused_as_when_read_whole(what):
    raw = _broken()[what]
    with pytest.raises(HierarchyError):
        parse_hierarchy(raw)
    for data in (raw, gzip.compress(raw)):
        for keep in (True, False):
            with pytest.raises(HierarchyError):
                _read(HierarchyReader(keep=keep), data, 9)


def test_a_damaged_or_cut_off_gzip_is_refused():
    packed = gzip.compress(_document(200))
    for data in (packed[:-20], packed[:60] + bytes(20) + packed[80:]):
        with pytest.raises(HierarchyError):
            _read(HierarchyReader(), data)


def test_reading_stops_where_there_is_no_more_room():
    raw = b'{"rows":[' + b",".join([b'["n","n","some label","x",1,""]'] * 200_000) + b"]}"
    packed = gzip.compress(raw)
    reader = HierarchyReader(max_held=2_000_000)
    with pytest.raises(HierarchyMemory) as over:
        _read(reader, packed, len(packed))
    assert 2_000_000 < over.value.args[0] < 6_000_000 < len(raw)
    limited = JsonMemberReader("rows", lambda *_: None, max_raw=2_000_000)
    with pytest.raises(DocumentTooLarge):
        limited.feed(packed)
    counting = HierarchyReader(keep=False, max_held=100_000)
    with pytest.raises(HierarchyError):  # the header is missing; the rows did not add up to anything
        _read(counting, packed, len(packed))
    assert counting.count == 200_000


def test_the_index_finds_every_record_of_a_key_in_order():
    rnd = random.Random(1)
    keys = array("q", [rnd.randrange(-20, 20) * 2**33 for _ in range(500)])
    skip = frozenset(rnd.sample(range(500), 40))
    index = HashIndex(keys, skip)
    for key in {*keys, 5}:
        assert list(index.find(key)) == [i for i, k in enumerate(keys) if k == key and i not in skip]
    assert list(HashIndex(array("q")).find(1)) == []
