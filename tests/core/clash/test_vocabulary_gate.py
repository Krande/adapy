"""The CI gate Decision 10 names, made a test: ``src/ada/clash`` and ``src/ada/assets`` must never
name a fabrication process, a vendor system or a provider package -- and a joint's ``type_key``
must be built from core vocabulary only. Follows the shape of
``tests/core/assets/test_layering_gate.py``.

Both packages are public and both are provider seams, which is the same rule twice: core's job is
to describe the SHAPE of a source -- an opaque format, a catalogue, a system of record -- and never
whose it is. The formats core genuinely implements (``ada.cadit.*``) are a different matter and are
not read by this gate: naming a format you can write is documentation, naming one you deliberately
cannot read is a design smell.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import ada.assets
import ada.clash
import ada.topo_model
from ada.api.connections.spec import MemberKind
from ada.clash import ClashOptions, run_clash_check
from ada.clash.classify import ANGLE_BUCKETS
from ada.sections.categories import BaseTypes
from ada.topo_model import build_topo_model

#: The packages as IMPORTED, not as paths under a checkout. The conda recipe runs this suite
#: against the INSTALLED package with no `src/` tree beside it, and no git repo of its own: a
#: `git grep` there searched whatever checkout happened to enclose the test files (the
#: feedstock's), found nothing, and so PASSED the gate below without reading a single clash file
#: -- only the self-check noticed. Reading the imported package's own files checks the code that
#: actually ships, in a checkout and in an install alike.
CLASH_PKG = Path(ada.clash.__file__).resolve().parent
TOPO_MODEL_PKG = Path(ada.topo_model.__file__).resolve().parent
ASSETS_PKG = Path(ada.assets.__file__).resolve().parent

# Decision 10's gate, as two checks rather than one word list -- because the rule is about
# COUPLING and only one of these is.
#
# WHAT THE RULE ACTUALLY IS. Identification, classification and matching must not know about a
# fabrication process: no `Weld` in what they build, no dependency on a detailing package, and a
# `type_key` assembled from core vocabulary only. The last of those is verified DIRECTLY further
# down, by parsing every key the demo produces against `MemberKind` / `BaseTypes` / the angle
# buckets -- a closed vocabulary, checked by a parser that is itself proven able to fail.
#
# WHY `weld` LEFT THE LIST. It was a proxy for the rule, and too blunt a one: the word is ordinary
# English and an ordinary MESH operation -- welding coincident vertices is exactly the kind of
# thing a plate pass may legitimately need, and the honest name for it is `weld`. Banning the word
# does not ban the coupling either (a fabrication branch called `bead_size` passes a word filter),
# so it cost real names and bought little. What indicates coupling is the TYPE and the PACKAGE, and
# those are what is checked now.
#: Vendor systems, by name.
FORBIDDEN = ("tekla", "e3d", "csg")

#: The `Weld` TYPE, case-sensitively. `ada.Weld` is a real core object and belongs in what a
#: generator returns (`ada.topo_model.detail_joints` builds beads with it); it must never appear in
#: identification. Capitalised so `weld(v)` -- vertices -- stays legal while `Weld(...)` does not.
FORBIDDEN_TYPE = r"\bWeld[A-Za-z_]*\b"


def _grep_package(pattern: str, pkg: Path, *, flags: int = re.IGNORECASE) -> list[str]:
    """``relpath:line: text`` for every case-insensitive match in the package's ``.py`` files.

    Every file on disk counts, committed or not, so a gate cannot pass by omission. An empty
    package is an error, not a clean result: a gate that read nothing proves nothing."""
    files = sorted(pkg.rglob("*.py"))
    assert files, f"no .py files under {pkg} -- the gate would pass without reading anything"
    rx = re.compile(pattern, flags)
    return [
        f"{f.relative_to(pkg.parent)}:{n}: {line.strip()}"
        for f in files
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
        if rx.search(line)
    ]


@pytest.mark.source_check
def test_asset_vocabulary_gate_is_empty():
    """``ada.assets`` is held to the same vocabulary as ``ada.clash``, and for a stronger reason.

    The asset grammar's whole claim is that a provider may keep a source format core has no reader
    for: the manifest carries opaque artefact roles, the build options are forwarded unread, and
    the concepts seam exists so core never learns what it is reading. A comment here naming one
    vendor's format is that claim breaking -- it says the design had a particular source in mind,
    and the next reader writes the next branch for it.
    """
    pattern = "|".join(FORBIDDEN)
    hits = _grep_package(pattern, ASSETS_PKG) + _grep_package(FORBIDDEN_TYPE, ASSETS_PKG, flags=0)
    assert not hits, (
        f"ada.assets names a vendor system ({FORBIDDEN}) or the `Weld` type:\n  "
        + "\n  ".join(hits)
        + "\n\nA provider's format is opaque to core by design; describe the SHAPE of a source "
        "(an opaque format, a catalogue, a system of record), never whose it is."
    )


#: ``ada.geom_compare`` compares two sources' tessellations and must not know whose either is: the
#: core list plus the vendor system and format names a comparison was first built against.
GEOM_COMPARE_FORBIDDEN = (*FORBIDDEN, "aveva", "rvm")


@pytest.mark.source_check
def test_geometry_comparison_names_no_source():
    import ada.geom_compare

    pkg = Path(ada.geom_compare.__file__).resolve().parent
    hits = _grep_package(r"\b(" + "|".join(GEOM_COMPARE_FORBIDDEN) + r")\b", pkg)
    assert not hits, (
        f"ada.geom_compare names a source ({GEOM_COMPARE_FORBIDDEN}):\n  "
        + "\n  ".join(hits)
        + "\n\nTwo geometry sources of the same elements; never whose they are."
    )


@pytest.mark.source_check
def test_clash_names_no_vendor_system_or_detailing_package():
    pattern = "|".join(FORBIDDEN)
    hits = _grep_package(pattern, CLASH_PKG)
    assert not hits, (
        f"ada.clash names a vendor system ({FORBIDDEN}):\n  "
        + "\n  ".join(hits)
        + "\n\nIdentification depends on no provider (Decision 10). Describe the SHAPE of a "
        "source, never whose it is."
    )


@pytest.mark.source_check
def test_clash_builds_no_weld_type():
    """The half of Decision 10 that is about coupling rather than wording.

    `ada.Weld` may appear in what a GENERATOR returns and nowhere in identification: a pass that
    constructed one would be deciding a fabrication outcome while pretending to measure geometry.
    Case-sensitive on purpose -- `weld(v)` on vertices is an ordinary mesh operation and stays
    legal.
    """
    hits = _grep_package(FORBIDDEN_TYPE, CLASH_PKG, flags=0)
    assert not hits, (
        "ada.clash names the `Weld` type:\n  "
        + "\n  ".join(hits)
        + "\n\nA `Weld` belongs to a generator's OUTPUT, never to identification, classification "
        "or matching."
    )


@pytest.mark.source_check
def test_the_gate_can_actually_fail():
    """A gate that cannot fail proves nothing -- the type IS findable where it belongs."""
    hits = _grep_package(FORBIDDEN_TYPE, TOPO_MODEL_PKG, flags=0)
    assert hits, "expected the `Weld` type in core's own detailing (topo_model.detail_joints)"
    # ...and the pattern must NOT fire on the mesh sense, or it would force worse names on honest
    # code -- the reason the bare word left the term list.
    assert not re.search(FORBIDDEN_TYPE, "v0 = weld(index[o + e])")
    assert not re.search(FORBIDDEN_TYPE, "def weld_vertices(points):")
    assert re.search(FORBIDDEN_TYPE, "from ada import Weld")


# ── the type key's vocabulary, verified by parsing it (not by eyeballing) ────


def _allowed_vocabulary():
    kinds = {k.name for k in MemberKind}
    sections = {bt.value.upper() for bt in BaseTypes} | {"PLATE"}
    member_types = {"COLUMN", "GIRDER", "BRACE"}
    buckets = set(ANGLE_BUCKETS) | {"unknown"}
    return kinds, sections, member_types, buckets


def _assert_key_uses_only_core_vocabulary(type_key: str) -> None:
    kinds, sections, member_types, buckets = _allowed_vocabulary()
    count_str, members_str, bucket = type_key.split("|")
    assert count_str.isdigit()
    assert bucket in buckets, f"{bucket!r} is not a declared angle bucket"
    for token in members_str.split("+"):
        parts = token.split(":")
        assert parts[0] in kinds, f"{parts[0]!r} is not a MemberKind name"
        if len(parts) > 1:
            assert parts[1] in sections, f"{parts[1]!r} is not a section family"
        if len(parts) > 2:
            assert parts[2] in member_types, f"{parts[2]!r} is not a member_type"
        assert len(parts) <= 3


def test_demo_type_keys_use_only_core_vocabulary():
    model = build_topo_model()
    result = run_clash_check(model, source_key="demo", options=ClashOptions(include_plate_joints=False))
    assert result.joints, "expected the demo to yield joints to check keys against"
    for joint in result.joints:
        _assert_key_uses_only_core_vocabulary(joint.type_key)


def test_a_key_naming_something_outside_the_vocabulary_is_rejected_by_the_parser():
    """The parser above can actually fail -- pin that on an invented, disallowed token."""
    with pytest.raises(AssertionError):
        _assert_key_uses_only_core_vocabulary("2|BEAM:WELD:GIRDER+BEAM:I:GIRDER|perpendicular")


@pytest.mark.source_check
def test_core_asset_style_gate_also_covers_the_result_and_match_modules():
    # Explicit per-module check in addition to the directory-wide grep above, so a future file
    # split under src/ada/clash cannot narrow the gate by accident. builtin_specs.py carries the
    # no exceptions: the gate is blunt on purpose, so it is checked line by
    # line rather than as a whole file.
    for module in ("result.py", "classify.py", "match.py", "identify.py", "__init__.py"):
        path = CLASH_PKG / module
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN:
            assert not re.search(token, text, re.IGNORECASE), f"{module} names {token!r}"
        assert not re.search(FORBIDDEN_TYPE, text), f"{module} names the `Weld` type"

    builtin_specs = (CLASH_PKG / "builtin_specs.py").read_text(encoding="utf-8")
    offending_lines = [
        f"src/ada/clash/builtin_specs.py:{i}:{line}"
        for i, line in enumerate(builtin_specs.splitlines(), start=1)
        if re.search("|".join(FORBIDDEN), line, re.IGNORECASE)
    ]
    assert not offending_lines, (
        "src/ada/clash must name no fabrication term at all. The one line that used to need an "
        "exception (a config key forwarded to a built-in joint class) now forwards config by "
        "SIGNATURE instead, so the gate needs no carve-out -- keep it that way: an allowlist is "
        "the thing that grows."
    )


@pytest.mark.source_check
def test_the_vendor_gate_catches_a_planted_vendor_name(tmp_path):
    """The vendor half of the gate can fail too: a vendor name planted in a package is
    found, by substring for the core list and bounded for geom_compare's."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "mod.py").write_text("# exported from Tekla\nx = 'aveva-export'\ncsg_mesh = 1\nnothing = 2\n")
    hits = _grep_package("|".join(FORBIDDEN), pkg)
    assert [h.split(":")[1] for h in hits] == ["1", "3"]
    bounded = _grep_package(r"\b(" + "|".join(GEOM_COMPARE_FORBIDDEN) + r")\b", pkg)
    assert [h.split(":")[1] for h in bounded] == ["1", "2"], "bounded like \\b: csg_mesh does not match"
