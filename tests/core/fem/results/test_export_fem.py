"""FEM (input-deck) export from a SIN results file.

SESTRA echoes the whole input file into the SIN, so the export is extraction:
input records verbatim, result records dropped, standard Input Interface File
text out. Pinned here: the drop rule, the record layouts a reader depends on
(logical NFIELD only where the manual says so), the text-record name
round-trip, and that the exported deck describes the same mesh as the SIN.
"""

from io import StringIO

import numpy as np

from ada.fem.formats.sesam.read.deck_records import read_deck_records
from ada.fem.formats.sesam.results.export_fem import (
    _DATE_LINE_MARKER,
    _date_lines,
    _write_text_records,
    export_fem_text,
    is_result_record,
)
from ada.fem.formats.sesam.results.read_sif import read_sif_file
from ada.fem.formats.sesam.results.read_sin import read_sin_file

_SIN = "cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIN"


class _FakeSin:
    """A minimal stand-in for :class:`SinFile`, carrying only what
    :func:`write_fem`'s text-record path reads: no binary decode needed to
    pin the DATE record's *write* side, which is where the DATE-head defect
    sits (the SIN fixture in this repo has no DATE record to decode from —
    not every synthetic deck needs one, but the writer must still cope when
    SESTRA happens to echo one back)."""

    def __init__(self, text_records: dict):
        self.type_blocks = {name: object() for name in text_records}
        self._text = text_records

    def iter_text_records(self, name):
        return iter(self._text.get(name, []))


def test_date_lines_drop_control_bytes_and_wrap_at_72():
    """``iter_text_records`` hands back DATE's four banner lines collapsed
    into one string (the SIN stores no line breaks); when a line was padded
    with NUL instead of spaces, those bytes used to survive as control
    characters in the middle of the exported text (the old writer only
    ``rstrip``ped the very end of the whole blob). Every character here must
    be printable ASCII, and the 72-wide wrap must be exact."""
    garbled = "DATE:     2024-01-01    TIME:  08:00\x00\x00\x00PROGRAM:  ADA python   VERSION: 1\x00\x00"
    lines = _date_lines(garbled)
    assert all(line.isascii() and line.isprintable() for line in lines)
    assert all(len(line) <= 72 for line in lines)
    assert "\x00" not in "".join(lines)


def test_date_lines_never_empty():
    # NRECS must be at least 1: a zero-line DATE record is not well-formed.
    assert _date_lines("") == [""]


def test_date_lines_split_on_the_real_sins_line_marker_leaving_no_stray_header_bytes():
    """A real SESTRA .SIN does not store DATE's four banner lines back to back with nothing
    between them: each is led by its own 4-byte marker (confirmed against a real file), never a
    stored line break. Synthesised here with neutral banner text, not copied from any real file.
    An earlier version of this function only dropped non-printable bytes and rewrapped blindly at
    72 characters, which left the marker's own printable byte (an ASCII "H") IN the text -- a
    stray "H" opening every line but the first, and every later line shifted by the marker's
    width. Splitting on the marker instead recovers the four lines exactly, each already carrying
    its own leading 8 blanks, as SESTRA writes them."""
    line1 = "        DATE:     01-Jan-2024         TIME:         00:00:00".ljust(72)
    line2 = "        PROGRAM:  a solver              VERSION:      1.0.0".ljust(72)
    line3 = "        COMPUTER: a test machine         INSTALLATION:".ljust(72)
    line4 = "        USER:     a test user            ACCOUNT:"  # the real file's last line is
    # shorter too: only the very end of the whole blob is ever rstrip-ped.
    real_layout = _DATE_LINE_MARKER.join(["", line1, line2, line3, line4])

    lines = _date_lines(real_layout)

    assert lines == [line1, line2, line3, line4]
    assert all(not line.startswith("H") for line in lines), "no stray marker byte opens a line"
    assert all(line.isascii() for line in lines)


def test_date_record_from_the_real_sin_byte_layout_has_no_double_indent():
    """`_write_text_records`'s DATE branch end to end, fed text laid out the way a real SESTRA
    .SIN stores it (marker-led lines, see the `_date_lines` test above for why that matters): the
    written lines are exactly the source ones, with no second 8-blank indent piled on top of the
    one each line already carries (the old writer's `f"        {text_line}"` doubled it)."""
    line1 = "        DATE:     01-Jan-2024         TIME:         00:00:00".ljust(72)
    line2 = "        PROGRAM:  a solver              VERSION:      1.0.0".ljust(72)
    line3 = "        COMPUTER: a test machine         INSTALLATION:".ljust(72)
    line4 = "        USER:     a test user            ACCOUNT:"
    real_layout = _DATE_LINE_MARKER.join(["", line1, line2, line3, line4])
    sin = _FakeSin({"DATE": [((1.0, 0.0, 4.0), real_layout)]})
    out = StringIO()
    _write_text_records(sin, "DATE", out)
    lines = out.getvalue().splitlines()

    assert lines[1:] == [line1, line2, line3, line4]
    head = lines[0]
    *_, nrecs, nbyte = (float(x) for x in head[8:].split())
    assert (nrecs, nbyte) == (4.0, 72.0)


def test_date_record_is_well_formed_and_round_trips():
    """Pins the DATE-head defect: the DATE head used to be ``(4, TYPE,
    SUBTYPE, 1)`` — NFIELD inserted where it does not belong, and NRECS
    hard-coded to 1 regardless of how many banner lines there really were.
    The correct head is ``TYPE SUBTYPE NRECS NBYTE`` with no NFIELD word,
    and a stray second DATE record (seen on a real SESTRA file) must not be
    emitted twice ahead of IDENT."""
    garbled = (
        "DATE:     2024-01-01    TIME:  08:00\x00\x00\x00"
        "PROGRAM:  ADA python   VERSION: 1\x00\x00"
        "COMPUTER: X86 Windows   INSTALLATION:\x00"
        "USER:     redacted      ACCOUNT:    "
    )
    sin = _FakeSin({"DATE": [((1.0, 0.0, 99.0), garbled), ((1.0, 0.0, 99.0), "a stray duplicate, ignored")]})
    out = StringIO()
    _write_text_records(sin, "DATE", out)
    text = out.getvalue()

    assert text.isascii()
    assert "\x00" not in text
    lines = text.splitlines()
    head = lines[0]
    assert head.startswith("DATE")
    type_, subtype, nrecs, nbyte = (float(x) for x in head[8:].split())
    assert (type_, subtype, nbyte) == (1.0, 0.0, 72.0)
    assert nrecs == len(lines) - 1  # exactly one DATE head, NRECS banner lines, no duplicate

    # Round trip through adapy's own FEM-deck reader: wrapped in a minimal
    # deck, DATE's NRECS must correctly tell the reader how many lines to
    # skip (it does not otherwise parse the banner).
    deck_text = (
        "IDENT     1.00000000E+00  1.00000000E+00  3.00000000E+00  0.00000000E+00\n"
        + text
        + "IEND      0.00000000E+00  0.00000000E+00  0.00000000E+00  0.00000000E+00\n"
    )
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        deck_path = pathlib.Path(tmp) / "deck.FEM"
        deck_path.write_text(deck_text, encoding="ascii")
        deck = read_deck_records(deck_path)
    assert deck.numeric["IDENT"] == [[1.0, 1.0, 3.0, 0.0]]


def test_result_record_rule():
    for name in ("RVNODDIS", "RDPOINTS", "RBLODCMB", "RSUMREAC", "TDRESREF"):
        assert is_result_record(name), name
    for name in ("GNODE", "GELMNT1", "TDMATER", "TDSETNAM", "UNITS", "BNBCD", "SCONCEPT"):
        assert not is_result_record(name), name


def test_export_drops_results_and_keeps_the_input_deck(fem_files):
    text = export_fem_text(fem_files / _SIN)
    cards = {line.split()[0] for line in text.splitlines() if line and not line[0].isspace()}
    assert not any(is_result_record(c) for c in cards), sorted(cards)
    # The deck itself: mesh, thickness, material, boundary conditions.
    assert {"GNODE", "GCOORD", "GELMNT1", "GELREF1", "GELTH", "MISOSEL", "BNBCD"} <= cards
    # An input file leads with IDENT (synthesised when the SIN has no block)
    # and ends with IEND.
    lines = text.splitlines()
    assert lines[0].startswith("IDENT")
    assert lines[-1].startswith("IEND")


def test_exported_fem_describes_the_same_mesh(fem_files, tmp_path):
    sin_result = read_sin_file(fem_files / _SIN)
    fem_path = tmp_path / "exported.FEM"
    fem_path.write_text(export_fem_text(fem_files / _SIN), encoding="ascii")

    # The exported text parses through the same SIF machinery — geometry,
    # element table and material names identical to the SIN's.
    fem_result = read_sif_file(fem_path)
    assert np.allclose(
        np.sort(np.asarray(fem_result.mesh.nodes.identifiers, dtype=int)),
        np.sort(np.asarray(sin_result.mesh.nodes.identifiers, dtype=int)),
    )
    n_elems = lambda res: sum(len(b.identifiers) for b in res.mesh.elements)  # noqa: E731
    assert n_elems(fem_result) == n_elems(sin_result)
    assert {m.name for m in fem_result.mesh.materials.values()} == {m.name for m in sin_result.mesh.materials.values()}
    # And, being result-less, it carries no result steps — the whole point.
    assert fem_result.get_steps() == []


def test_rest_converter_serves_sin_to_fem(fem_files):
    """The .sin → fem registry cell the toolbar export rides: same extraction,
    dispatched through the worker's convert() entry point, bytes out."""

    from ada.comms.rest.converter import convert, result_bytes

    out = convert(fem_files / _SIN, "models/x.sin", "fem")
    data = result_bytes(out)
    assert data.startswith(b"IDENT")
    assert b"RVNODDIS" not in data and b"RDPOINTS" not in data
    assert b"GELMNT1" in data and b"MISOSEL" in data


def test_every_input_record_type_survives_the_export(fem_files):
    """The drop rule is the ONLY filter: every non-result record type the SIN
    stores appears in the FEM text — sets, loads, load cases, boundary
    conditions included, whichever of them a given deck carries."""

    from ada.fem.formats.sesam.results.sin_reader import open_sin

    sin = open_sin(fem_files / _SIN)
    text = export_fem_text(fem_files / _SIN)
    emitted = {line.split()[0] for line in text.splitlines() if line and not line[0].isspace()}
    expected = {name for name in sin.type_blocks if not is_result_record(name)}
    assert expected <= emitted, sorted(expected - emitted)


def test_convert_page_offers_fem_for_a_sin():
    """The Convert page and the file gallery list targets straight from the
    registry, so the new cell is exposed there without UI changes."""

    from ada.comms.rest.converter import supported_targets_for

    assert "fem" in supported_targets_for("models/deck.sin")
    assert "fem" in supported_targets_for("models/DECK.SIN")


def _loaded_sin(path):
    """One beam element with a load of each kind the reader only counts, two of the first."""
    from ada.fem.formats.sesam.results.sin_writer import SinDeck, write_sin

    deck = SinDeck()
    for i, x in ((1, 0.0), (2, 2.0)):
        deck.add("GNODE", [i, i, 6, 123456])
        deck.add("GCOORD", [i, x, 0, 0])
    deck.add("GELMNT1", [1, 1, 15, 0, 1, 2])
    deck.add("GELREF1", [1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 1])
    deck.add("GUNIVEC", [1, 0, 0, 1])
    deck.add("GPIPE", [1, 0.18, 0.2, 0.01, 1, 1])
    deck.add("MISOSEL", [1, 2.1e11, 0.3, 7850, 0, 0, 1, 3.55e8])
    deck.add_text("TDMATER", 1, "S355")
    deck.add_text("TDSECT", 1, "PIPE")
    for value in (100.0, 200.0):
        deck.add("BELOAD1", [1, 1, 0, 0, 1, 0, 0, 1, 0, 0, value, 0, 0, value, 0, 0])
    deck.add("BGRAV", [1, 0, 0, 0, 0, 0, -9.81])
    deck.add("BNACCLO", [1, 1, 0, 0, 2, 6, 1, 0, 0, 0, 0, 0])
    deck.add("BNLOAD", [1, 1, 0, 0, 2, 6, 10, 0, 0, 0, 0, 0])
    return write_sin(deck, path)


def test_a_sin_read_as_a_model_names_the_loads_it_leaves_out_of_the_deck(tmp_path):
    """The records the reader only counts aren't written to the deck it reads; the model and the report are those
    of the whole deck."""
    from ada.cadit.load import load_source
    from ada.fem.formats import conversion_report

    sin = _loaded_sin(tmp_path / "loaded.SIN")
    nameless = tmp_path / "upload"  # as a worker's copy may be
    nameless.write_bytes(sin.read_bytes())
    deck = tmp_path / "loaded.FEM"
    deck.write_text(export_fem_text(sin), encoding="ascii")

    seen = []
    for path, ext in ((deck, ".fem"), (sin, None), (nameless, ".sin")):
        with conversion_report.collect() as report:
            model = load_source(path, ext)
        (part,) = [p for p in model.get_all_parts_in_assembly() if len(p.fem.elements)]
        loads = {f.keyword: f.count for f in report.of_kind(conversion_report.OMITTED)}
        seen.append((part.name, [e.id for e in part.fem.elements], [s.name for s in part.sections], loads))
    assert seen[0] == seen[1] == seen[2]
    assert seen[0][-1] == {"BELOAD1": 2, "BGRAV": 1, "BNACCLO": 1, "BNLOAD": 1}
