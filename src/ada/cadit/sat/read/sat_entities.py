from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from ada.cadit.sat.store import SatStore


@dataclass
class AcisSubType:
    type: str
    chunks: list[str]
    parent_record: AcisRecord
    _string: str

    def get_as_string(self) -> str:
        return self._string

    @staticmethod
    def from_string(s: str, parent_record: AcisRecord) -> AcisSubType:
        chunks = s.split()
        return AcisSubType(chunks[0], chunks, parent_record, s)


# ACIS writes an entity-header block between a record's attribute pointer and
# the record's own data. Older save formats omit that block entirely (observed
# on files written at save version 500), and its width is not the same for every
# record family: general entities carry ``<int> <int> $ptr``, while ATTRIB -
# and, in every layout observed, TRANSFORM - carry a single ``<int>``.
#
# Every chunk offset in this package is written against the block-present
# layout, so a record missing the block has each of its fields three (or one)
# slots to the left. Reading a face's loop pointer at the fixed offset then
# lands on the surface pointer instead, and the "next loop" chase walks off the
# end of an unrelated record and tries to resolve the ``#`` end-of-record marker
# as a record id. Pad the absent block at parse time so a single layout reaches
# the rest of the reader.
#
# The pad is ``$-1`` - the null pointer - so a field the old format never wrote
# resolves to "nothing" rather than to some other record if it is ever read.
_ABSENT_FIELD = "$-1"

#: Width of the entity-header block, by record family.
_NARROW_BLOCK = 1
_WIDE_BLOCK = 3


def _is_int_token(token: str) -> bool:
    try:
        int(token)
    except ValueError:
        return False
    return True


def _entity_block_width(record_type: str) -> int:
    return _NARROW_BLOCK if record_type.endswith("attrib") or record_type == "transform" else _WIDE_BLOCK


def _has_entity_block(chunks: list[str], width: int) -> bool:
    """Does this record already carry its entity-header block?

    The block's leading fields are integers and - for the wide form - its last
    field is a pointer. A record that omits the block has its own data there
    instead, which begins with a pointer for every topology record and with a
    coordinate for every geometry one; neither can be mistaken for the block.
    """
    if width == _NARROW_BLOCK:
        return len(chunks) > 3 and _is_int_token(chunks[3])
    return len(chunks) > 5 and _is_int_token(chunks[3]) and _is_int_token(chunks[4]) and chunks[5].startswith("$")


def normalize_entity_block(chunks: list[str]) -> list[str]:
    """Return ``chunks`` in the block-present layout, padding the block if absent."""
    if len(chunks) < 3:
        return chunks
    width = _entity_block_width(chunks[1])
    if _has_entity_block(chunks, width):
        return chunks
    return chunks[:3] + [_ABSENT_FIELD] * width + chunks[3:]


class _GivenTokens(tuple):
    """Tokens somebody gave a record, instead of those its text has: they cannot be split from it again."""

    __slots__ = ()


class AcisRecord:
    """One record of an ACIS body: its text, and its tokens as :attr:`chunks`.

    The text is split when the tokens are first asked for. A record in a store then leaves it to the store
    (:meth:`SatStore.keep_split`) how long they are kept: split, a record is several times the size of its text, and
    most are looked at for the length of one face or not at all.

    The tokens are a tuple, so that they can be let go of and split again without a look at whether somebody changed
    them. To change a record, assign to ``chunks``: assigned tokens are kept for good.
    """

    __slots__ = ("type", "index", "_string", "_chunks", "sat_store")

    def __init__(
        self,
        type: str,
        chunks: Iterable[str] | None,
        index: int,
        _string: str | None,
        sat_store: SatStore | None = None,
    ):
        self.type = type
        self.index = index
        self._string = _string
        self._chunks = None if chunks is None else _GivenTokens(chunks)
        self.sat_store = sat_store

    @staticmethod
    def from_string(s: str) -> AcisRecord:
        head = s.split(None, 2)
        return AcisRecord(sys.intern(head[1]), None, int(head[0][1:]), s)

    @property
    def chunks(self) -> tuple[str, ...]:
        chunks = self._chunks
        if chunks is None:
            chunks = self._chunks = tuple(normalize_entity_block(self._string.split()))
            if self.sat_store is not None:
                self.sat_store.keep_split(self)
        return chunks

    @chunks.setter
    def chunks(self, chunks: Iterable[str]) -> None:
        self._chunks = _GivenTokens(chunks)

    def drop_chunks(self) -> None:
        """Forget the tokens, to be split from the text again when next asked for; not those assigned to it."""
        if type(self._chunks) is tuple:
            self._chunks = None

    @property
    def name_ref(self) -> str:
        """``chunks[2]``, what the record's name is found by, without splitting the rest of it for that."""
        if self._chunks is not None:
            return self._chunks[2]
        return self._string.split(None, 3)[2]

    def __eq__(self, other) -> bool:
        if other.__class__ is not self.__class__:
            return NotImplemented
        return (self.type, self.chunks, self.index, self._string, self.sat_store) == (
            other.type,
            other.chunks,
            other.index,
            other._string,
            other.sat_store,
        )

    __hash__ = None

    def get_as_string(self) -> str:
        return self._string

    def get_name(self) -> str:
        return self.sat_store.get_name(self.name_ref)

    def get_sub_type_str(self):
        spline_data_str = self.get_as_string()
        split_data = spline_data_str.split("{", 1)
        return split_data[1].rsplit("}")[0].strip() + " }"

    def get_sub_type(self) -> AcisSubType:
        return AcisSubType.from_string(self.get_sub_type_str(), self)

    def __repr__(self):
        return f"AcisRecord(index={self.index}, type={self.type})"
