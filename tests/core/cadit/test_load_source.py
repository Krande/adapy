"""``ada.cadit.load.load_source``: one "read this file" function for the worker, the local server,
the clash code and the browser.

Pinned here: the reader each extension gets, the extension spellings it accepts, the members-only
IFC read, the STEP reader choice, the parse cache, that the REST layer's ``UnsupportedFormat`` and
``_load_with_ada`` are the loader's, and that the browser dispatcher reads through it.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

import ada
from ada.cadit import load
from ada.cadit.load import UnsupportedFormat, load_source, normalize_ext

ROOT = pathlib.Path(__file__).resolve().parents[3]
FILES = ROOT / "files"


@pytest.fixture
def calls(monkeypatch):
    """Record which factory reads a file (and with what), instead of reading it."""
    seen: list[tuple] = []

    def _factory(name):
        def _read(path, *a, **kw):
            seen.append((name, pathlib.Path(path).suffix.lower(), kw))
            return ada.Assembly()

        return _read

    for name in ("from_ifc", "from_step", "from_genie_xml", "from_fem", "from_acis"):
        monkeypatch.setattr(ada, name, _factory(name))
    import ada.cadit.ifc.backend as ifc_backend

    monkeypatch.setattr(ifc_backend, "read_ifc_members_model", _factory("members"))
    monkeypatch.delenv("ADA_ASSEMBLY_CACHE", raising=False)
    return seen


def _src(tmp_path, name: str) -> pathlib.Path:
    p = tmp_path / name
    p.write_bytes(b"not read: the factories are recorded")
    return p


@pytest.mark.parametrize(
    ("name", "factory"),
    [
        ("m.ifc", "from_ifc"),
        ("m.step", "from_step"),
        ("m.stp", "from_step"),
        ("m.xml", "from_genie_xml"),
        ("m.gnx", "from_genie_xml"),
        ("m.inp", "from_fem"),
        ("m.fem", "from_fem"),
        ("m.sat", "from_acis"),
        ("m.acis", "from_acis"),
    ],
)
def test_each_extension_has_its_reader(tmp_path, calls, name, factory):
    load_source(_src(tmp_path, name))
    assert [c[0] for c in calls] == [factory]


@pytest.mark.parametrize("ext", [".stp", "stp", "STP", ".STP", None])
def test_extension_spellings(tmp_path, calls, ext):
    load_source(_src(tmp_path, "m.stp"), ext)
    assert [c[0] for c in calls] == ["from_step"]


def test_ext_names_the_format_when_the_file_lost_its_suffix(tmp_path, calls):
    load_source(_src(tmp_path, "upload"), ".inp")
    assert [c[0] for c in calls] == ["from_fem"]


def test_normalize_ext():
    assert normalize_ext("FEM") == ".fem"
    assert normalize_ext(None, "a/b.IFC") == ".ifc"
    assert normalize_ext("", None) == ""


def test_unsupported_extension(tmp_path, calls):
    with pytest.raises(UnsupportedFormat):
        load_source(_src(tmp_path, "m.dwg"))
    assert not calls


def test_the_rest_layer_catches_the_loaders_unsupported_format():
    from ada.comms.rest.converter import UnsupportedFormat as RestUnsupportedFormat
    from ada.comms.rest.converters.registry import (
        UnsupportedFormat as RegistryUnsupportedFormat,
    )

    assert RestUnsupportedFormat is UnsupportedFormat is RegistryUnsupportedFormat
    assert issubclass(UnsupportedFormat, ValueError)


def test_the_rest_layer_reads_what_the_loader_reads():
    from ada.comms.rest.converters.keys import _ADA_LOADABLE_EXTS, _GXML_SOURCE_EXTS

    assert _ADA_LOADABLE_EXTS == load.SOURCE_EXTS
    assert _GXML_SOURCE_EXTS == load.GENIE_SOURCE_EXTS


def test_members_reads_an_ifc_by_its_members_only(tmp_path, calls):
    load_source(_src(tmp_path, "m.ifc"), members=True)
    load_source(_src(tmp_path, "m.stp"), members=True)  # no members read for other formats
    assert [c[0] for c in calls] == ["members", "from_step"]


@pytest.mark.parametrize(("platform", "expected"), [("linux", None), ("emscripten", "kernel_free")])
def test_step_reader_defaults_to_the_runtimes(tmp_path, calls, monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    load_source(_src(tmp_path, "m.stp"))
    assert calls[0][2]["reader"] == expected


def test_an_explicit_step_reader_wins(tmp_path, calls, monkeypatch):
    monkeypatch.setattr(sys, "platform", "emscripten")
    load_source(_src(tmp_path, "m.stp"), step_reader="tolerant")
    assert calls[0][2]["reader"] == "tolerant"


def test_load_with_ada_is_the_loader(tmp_path, calls):
    from ada.comms.rest.converters.ada_load import _load_with_ada

    _load_with_ada(_src(tmp_path, "m.ifc"), ".ifc", ifc_members=True)
    _load_with_ada(_src(tmp_path, "m.ifc"), ".ifc")
    assert [c[0] for c in calls] == ["members", "from_ifc"]


def test_parse_cache_serves_a_second_read(tmp_path, monkeypatch):
    monkeypatch.setenv("ADA_ASSEMBLY_CACHE", "1")
    monkeypatch.setenv("ADA_ASSEMBLY_CACHE_DIR", str(tmp_path / "cache"))
    src = tmp_path / "m.stp"
    src.write_bytes((FILES / "step_files/as1-oc-214.stp").read_bytes())
    first = load_source(src)
    reads = []
    monkeypatch.setattr(ada, "from_step", lambda *a, **k: reads.append(1))
    second = load_source(src)
    assert not reads, "the second read went to the parser, not the cache"
    assert second is not first
    n = lambda a: sum(len(p.shapes) for p in a.get_all_parts_in_assembly(include_self=True))  # noqa: E731
    assert n(second) == n(first) > 0


# --------------------------------------------------------------------------- the browser dispatcher


@pytest.mark.parametrize(
    ("fmt", "ext", "name", "factory"),
    [
        ("ifc", "ifc", "m.ifc", "from_ifc"),
        ("step", "step", "m.step", "from_step"),
        ("stp", "STP", "m.stp", "from_step"),
        ("sat", "acis", "m.acis", "from_acis"),
        ("genie", "gnx", "m.gnx", "from_genie_xml"),
        ("fem", "inp", "m.inp", "from_fem"),
        ("fem", "FEM", "m.FEM", "from_fem"),
    ],
)
def test_the_browser_dispatcher_reads_through_the_loader(tmp_path, calls, fmt, ext, name, factory):
    from ada.cadit import wasm_convert

    wasm_convert._load_assembly(fmt, str(_src(tmp_path, name)), ext)
    assert [c[0] for c in calls] == [factory]
    if factory == "from_step":
        assert calls[0][2]["reader"] == "kernel_free"  # the browser's reader, on any platform


def test_the_browser_dispatcher_without_an_ext(tmp_path, calls):
    from ada.cadit import wasm_convert

    wasm_convert._load_assembly("genie", str(_src(tmp_path, "upload")))
    assert [c[0] for c in calls] == ["from_genie_xml"]
    with pytest.raises(RuntimeError, match="no loader"):
        wasm_convert._load_assembly("mesh", str(_src(tmp_path, "m.obj")))


def test_the_browser_builds_fem_concept_objects_for_cad_targets():
    """The deck is read as the worker reads it; the browser's CAD targets then get one concept
    object per element (what ``from_fem(create_concept_objects=True)`` gave before)."""
    from ada.cadit import wasm_convert

    deck = FILES / "fem_files/sesam/beamMassT1.FEM"
    asm = wasm_convert._load_assembly("fem", str(deck), "FEM")
    want = ada.from_fem(deck, create_concept_objects=True)
    objs = lambda a: sorted(o.name for o in a.get_all_physical_objects())  # noqa: E731
    assert objs(asm) == objs(want) and objs(asm)


def test_to_pickle_warns_naming_the_shapes_that_lose_their_geometry(tmp_path, monkeypatch, caplog):
    from ada.api.primitives.base import Shape
    from ada.config import logger

    monkeypatch.setattr(logger, "propagate", True)
    shape = Shape("rawbody", None)
    shape._occ_cache = object()
    a = ada.Assembly("A") / [ada.Part("P") / shape]
    assert a.shapes_losing_geometry_on_pickle() == ["rawbody"]
    with caplog.at_level("WARNING", logger=logger.name):
        a.to_pickle(tmp_path / "a.pkl")
    assert "rawbody" in caplog.text


def test_to_pickle_is_quiet_for_parametric_shapes(tmp_path):
    a = ada.Assembly("A") / [ada.Part("P") / ada.PrimBox("box", (0, 0, 0), (1, 1, 1))]
    a.get_all_physical_objects()  # builds nothing
    assert a.shapes_losing_geometry_on_pickle() == []


def test_the_parse_cache_refuses_a_model_with_raw_bodies(tmp_path, monkeypatch):
    from ada.api.primitives.base import Shape

    monkeypatch.setenv("ADA_ASSEMBLY_CACHE", "1")
    monkeypatch.setenv("ADA_ASSEMBLY_CACHE_DIR", str(tmp_path / "cache"))

    def read(path, *a, **k):
        shape = Shape("rawbody", None)
        shape._occ_cache = object()
        return ada.Assembly("A") / [ada.Part("P") / shape]

    reads = []
    monkeypatch.setattr(ada, "from_step", lambda *a, **k: reads.append(1) or read(*a))
    src = tmp_path / "m.stp"
    src.write_bytes(b"x")
    load_source(src)
    load_source(src)
    assert len(reads) == 2, "the second load was served from a cache that would hold empty shapes"
    assert not list((tmp_path / "cache").glob("*.pkl"))
