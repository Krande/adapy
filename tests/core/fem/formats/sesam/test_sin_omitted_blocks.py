"""A SIN type-block that cannot be decoded is left out of the read, but never quietly: it is
logged, listed on the SinFile and recorded as an omission in the conversion report."""

from __future__ import annotations

import pytest

from ada.fem.formats import conversion_report
from ada.fem.formats.sesam.results import sin_reader

SIN = "fem_files/cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIN"


@pytest.fixture
def corrupt_rvstress(monkeypatch):
    """Make the RVSTRESS block undecodable, as a corrupt block on disk would be."""
    real = sin_reader._decode_type_block

    def _decode(src, preamble_off, *args, **kwargs):
        name = bytes(src.read(preamble_off + 4, sin_reader.NAME_LEN)).decode("ascii", "replace").strip()
        if name == "RVSTRESS":
            raise ValueError("corrupt pointer table")
        return real(src, preamble_off, *args, **kwargs)

    monkeypatch.setattr(sin_reader, "_decode_type_block", _decode)


def test_an_undecodable_block_is_recorded_as_omitted(example_files, corrupt_rvstress):
    with conversion_report.collect() as report:
        with sin_reader.open_sin(example_files / SIN) as sin:
            types = set(sin.types)
            omitted = list(sin.omitted_blocks)

    assert "RVSTRESS" not in types and "RVNODDIS" in types  # the rest of the file still reads
    assert [(o.name, o.reason) for o in omitted] == [("RVSTRESS", "ValueError: corrupt pointer table")]
    (finding,) = report.of_kind(conversion_report.OMITTED)
    assert finding.stage == "sin reader" and finding.keyword == "RVSTRESS"
    assert "corrupt pointer table" in finding.reason
