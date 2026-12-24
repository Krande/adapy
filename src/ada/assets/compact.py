"""Large JSON documents read piece by piece, and kept as the text they are.

A hierarchy is one JSON object with a member that holds nearly all of it, an array of rows. Parsed
into Python objects it takes 4 to 7 times its size.
Here the document is decompressed and decoded a piece at a time, each item is parsed once to check
and index it, and what is kept is its text: :class:`CompactRecords`, little more than the document.

* :class:`JsonMemberReader` -- the reader: ``feed`` stored bytes (gzip or plain), ``finish``. It holds
  a window of the document, never all of it, and stops at ``max_raw`` decoded bytes
  (:class:`DocumentTooLarge`), whatever the size of the compressed object said.
* :class:`HashIndex` -- key to record numbers, in plain integer arrays.
"""

from __future__ import annotations

import codecs
import json
import re
import sys
import zlib
from array import array
from collections.abc import Sequence
from typing import Any, Callable, Iterator

__all__ = ["CompactRecords", "DocumentTooLarge", "HashIndex", "JsonMemberReader"]

#: Decoded text looked at in one go, and the largest single value (a row, a header field) accepted.
_WINDOW = 1024 * 1024
_MAX_VALUE = 16 * 1024 * 1024

_WS = re.compile(r"[ \t\r\n]*")
_decode = json.JSONDecoder().raw_decode


class DocumentTooLarge(ValueError):
    """The document is larger, decoded, than the reader may read."""


class CompactRecords(Sequence):
    """JSON arrays kept as text, each parsed when it is asked for: ``records[i]`` is a tuple."""

    __slots__ = ("buf", "ends")

    def __init__(self) -> None:
        self.buf = bytearray()  # each record's text and a comma
        self.ends = array("Q")

    def append(self, text: bytes) -> None:
        self.buf += text
        self.buf += b","
        self.ends.append(len(self.buf))

    def text(self, i: int) -> bytes:
        return bytes(self.buf[self.ends[i - 1] if i else 0 : self.ends[i] - 1])

    def value(self, i: int) -> Any:
        return json.loads(self.text(i))

    @property
    def held_bytes(self) -> int:
        return sys.getsizeof(self.buf) + sys.getsizeof(self.ends)

    def __len__(self) -> int:
        return len(self.ends)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return tuple(self[j] for j in range(*i.indices(len(self))))
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError(i)
        return tuple(self.value(i))

    def __iter__(self) -> Iterator[tuple]:
        return (tuple(self.value(i)) for i in range(len(self)))


class HashIndex:
    """``hash(key) -> record numbers``, ascending. Two keys with one 64-bit hash would be taken for
    the same; string hashes are salted per process, so no document can be made to do that."""

    __slots__ = ("keys", "_heads", "_next", "_mask")

    def __init__(self, keys: array, skip=frozenset()) -> None:
        size = 1
        while size < len(keys):
            size *= 2
        self.keys, self._mask = keys, size - 1
        heads, following, mask = array("I", bytes(4 * size)), array("I", bytes(4 * len(keys))), size - 1
        for i in range(len(keys) - 1, -1, -1):
            if i not in skip:
                bucket = keys[i] & mask
                following[i] = heads[bucket]
                heads[bucket] = i + 1
        self._heads, self._next = heads, following

    def find(self, key_hash: int) -> Iterator[int]:
        at = self._heads[key_hash & self._mask]
        while at:
            if self.keys[at - 1] == key_hash:
                yield at - 1
            at = self._next[at - 1]

    @property
    def held_bytes(self) -> int:
        return sum(sys.getsizeof(a) for a in (self.keys, self._heads, self._next))


class JsonMemberReader:
    """Reads one JSON object. ``on_item(key, value, text)`` is called for every item of its member
    ``member`` (``key`` is None in an array); the other members are returned by :meth:`finish`.

    Raises ``ValueError`` for anything that is not such a document. ``on_raw(n)`` is told the decoded
    bytes so far, before they are used."""

    def __init__(
        self,
        member: str,
        on_item: Callable[[str | None, Any, str], None],
        *,
        max_raw: int | None = None,
        on_raw: Callable[[int], None] | None = None,
    ) -> None:
        self.member, self.on_item, self.max_raw, self.on_raw = member, on_item, max_raw, on_raw
        self.header: dict[str, Any] = {}
        self.raw_bytes = 0
        self._unzip = None
        self._first: bytes | None = b""
        self._text, self._at, self._eof = "", 0, False
        self._chars = codecs.getincrementaldecoder("utf-8-sig")("surrogatepass")
        self._parser = self._document()
        next(self._parser)
        self._done = False

    # -- bytes in ----------------------------------------------------------------------------

    def feed(self, stored: bytes) -> None:
        if not stored:
            return
        if self._first is not None:
            stored = self._first + stored
            if len(stored) < 2:  # not enough to tell what it is
                self._first = stored
                return
            self._first = None
            if stored[:2] == b"\x1f\x8b":
                self._unzip = zlib.decompressobj(zlib.MAX_WBITS | 16)
        if self._unzip is None:
            view = memoryview(stored)
            for i in range(0, len(view), _WINDOW):
                self._raw(view[i : i + _WINDOW])
            return
        while stored:
            if self._unzip.eof:  # another gzip member
                self._unzip = zlib.decompressobj(zlib.MAX_WBITS | 16)
            try:
                self._raw(self._unzip.decompress(stored, _WINDOW))
            except zlib.error as exc:
                raise ValueError(f"gzip-framed but does not decompress: {exc}") from exc
            stored = self._unzip.unconsumed_tail or self._unzip.unused_data

    def finish(self) -> dict[str, Any]:
        if self._first:
            self._raw(self._first)
        if self._unzip is not None:
            while not self._unzip.eof:
                more = self._unzip.decompress(b"", _WINDOW)
                if not more:
                    raise ValueError("gzip-framed but cut off")
                self._raw(more)
        self._eof = True
        self._push(self._chars.decode(b"", True))
        if not self._done:
            raise ValueError("the JSON is cut off")
        return self.header

    def close(self) -> None:
        """Let go of the window and the callbacks. The reader and its generator refer to each other,
        so without this they, and what they were filling, stay until the garbage collector runs."""
        self._parser = self.on_item = self.on_raw = self._unzip = None
        self._text = ""

    def _raw(self, data) -> None:
        self.raw_bytes += len(data)
        if self.max_raw is not None and self.raw_bytes > self.max_raw:
            raise DocumentTooLarge(f"more than {self.max_raw} bytes")
        if self.on_raw is not None:
            self.on_raw(self.raw_bytes)
        self._push(self._chars.decode(data))

    def _push(self, text: str) -> None:
        self._text = self._text[self._at :] + text
        self._at = 0
        try:
            next(self._parser)
        except StopIteration:
            self._done = True
            self._parser = iter(lambda: None, 0)
            if self._text[self._at :].strip():
                raise ValueError("more after the end of the JSON document") from None
            self._text, self._at = "", 0

    # -- the grammar: a generator that yields when it needs more text ----------------------------

    def _more(self):
        if self._eof:
            raise ValueError("the JSON is cut off")
        yield

    def _char(self):
        while True:
            self._at = _WS.match(self._text, self._at).end()
            if self._at < len(self._text):
                return self._text[self._at]
            yield from self._more()

    def _expect(self, allowed: str):
        char = yield from self._char()
        if char not in allowed:
            raise ValueError(f"expected one of {allowed!r}, got {char!r}")
        self._at += 1
        return char

    def _value(self):
        """The next value, and its text."""
        yield from self._char()
        while True:
            try:
                value, end = _decode(self._text, self._at)
                # A number at the very end of the text may go on in the next piece.
                if end < len(self._text) or self._eof or isinstance(value, (str, list, dict)):
                    text = self._text[self._at : end]
                    self._at = end
                    return value, text
            except json.JSONDecodeError as exc:
                if self._eof or len(self._text) - self._at > _MAX_VALUE:
                    raise ValueError(f"not valid JSON: {exc.msg}") from exc
            yield from self._more()

    def _key(self):
        key, _ = yield from self._value()
        if not isinstance(key, str):
            raise ValueError("an object key is not a string")
        yield from self._expect(":")
        return key

    def _document(self):
        yield
        yield from self._expect("{")
        if (yield from self._char()) == "}":
            self._at += 1
            return
        while True:
            key = yield from self._key()
            opening = yield from self._char()
            if key == self.member and opening in "[{":
                if key in self.header:
                    raise ValueError(f"{key!r} is there twice")
                self.header[key] = [] if opening == "[" else {}
                yield from self._items(opening)
            else:
                self.header[key], _ = yield from self._value()
            if (yield from self._expect(",}")) == "}":
                return

    def _items_at_hand(self) -> None:
        """The items that are in the window whole and followed by a comma: nearly all, without the
        cost of being ready to stop within each."""
        text, at, on_item = self._text, self._at, self.on_item
        while True:
            try:
                value, end = _decode(text, at)
            except json.JSONDecodeError:
                break
            if text[end : end + 1] != ",":
                break
            on_item(None, value, text[at:end])
            at = end + 1
        self._at = at

    def _items(self, opening: str):
        self._at += 1
        closing = "]" if opening == "[" else "}"
        if (yield from self._char()) == closing:
            self._at += 1
            return
        while True:
            if opening == "[":
                self._items_at_hand()
            key = (yield from self._key()) if opening == "{" else None
            value, text = yield from self._value()
            self.on_item(key, value, text)
            if (yield from self._expect("," + closing)) == closing:
                return
