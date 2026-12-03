"""Per-engine capability registry (``supports_grouping``) + adapy-default's
handling of a grouped doc.

The capability flag is advertised per engine and rides in the worker heartbeat
(``procedural_engine_specs``); adapy-default reports ``supports_grouping=True``
(it maps ``groups``/``STRUCTURE_NAME`` to per-structure topology models, see
``ada.topo_model.structures``), and a capability engine registers its own flag."""

from __future__ import annotations

import pytest

from ada.topo_model import (
    procedural_engine_specs,
    register_procedural_engine_capabilities,
)
from ada.topo_model.compile import compile_procedural_doc
from ada.topo_model.engines import BUILTIN_ENGINES

_DOC = {
    "spaces": [
        {"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3},
        {"NAME": "Cell2", "X": 5, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3},
    ],
}


def _is_glb(data: bytes) -> bool:
    return data[:4] == b"glTF"


# ── capability registry / advertising ────────────────────────────────


def test_builtin_engines_grouping_flags():
    assert BUILTIN_ENGINES["adapy-default"]["supports_grouping"] is True


def test_specs_advertise_builtins_grouping_flags():
    specs = {s["slug"]: s for s in procedural_engine_specs()}
    # Every built-in engine is advertised, each with its own flag.
    assert set(BUILTIN_ENGINES) <= set(specs)
    assert specs["adapy-default"]["supports_grouping"] is True


def test_register_capabilities_is_idempotent_and_flags_grouping():
    register_procedural_engine_capabilities("cap-engine", supports_grouping=True)
    register_procedural_engine_capabilities("cap-engine", supports_grouping=True)  # replace, not dup
    matches = [s for s in procedural_engine_specs() if s["slug"] == "cap-engine"]
    assert len(matches) == 1
    assert matches[0] == {"slug": "cap-engine", "supports_grouping": True}
    # A built-in is unaffected by a registration under a different slug.
    default = next(s for s in procedural_engine_specs() if s["slug"] == "adapy-default")
    assert default["supports_grouping"] is True


# ── loft_profile: what an engine understands of loft_members ──


def test_builtin_engine_advertises_loft_profile():
    profile = BUILTIN_ENGINES["adapy-default"]["loft_profile"]
    assert profile["owns_structure"] is True
    assert set(profile["station_types"]) == {"rectangle", "circle", "intersection"}
    assert {"NAME", "INCLUDE", "LOFT_AXIS"} <= set(profile["honours"])


def test_specs_advertise_builtins_loft_profile():
    specs = {s["slug"]: s for s in procedural_engine_specs()}
    assert specs["adapy-default"]["loft_profile"]["owns_structure"] is True


def test_a_registration_without_loft_profile_omits_the_key():
    # Additive: an engine that never mentions loft_profile carries no such key
    # (never a falsy placeholder), same as the exact-dict assertion above pins
    # for supports_grouping alone.
    register_procedural_engine_capabilities("no-loft-engine", supports_grouping=False)
    spec = next(s for s in procedural_engine_specs() if s["slug"] == "no-loft-engine")
    assert "loft_profile" not in spec


def test_a_registration_carries_its_loft_profile():
    profile = {"station_types": ["rectangle"], "owns_structure": False, "honours": ["INCLUDE"]}
    register_procedural_engine_capabilities("loft-engine", supports_grouping=False, loft_profile=profile)
    spec = next(s for s in procedural_engine_specs() if s["slug"] == "loft-engine")
    assert spec["loft_profile"] == profile


# ── adapy-default acts on a grouped doc (per-structure placement) ────


def test_adapy_default_places_groups_as_structures():
    grouped = {
        "spaces": [
            {**_DOC["spaces"][0], "STRUCTURE_NAME": "Group A"},
            {**_DOC["spaces"][1], "STRUCTURE_NAME": "Group B"},
        ],
        "groups": [
            {"name": "Group A", "blueprint": "steel_stru", "origin": (0, 0, 0)},
            {"name": "Group B", "blueprint": "none", "origin": (50, 0, 0)},
        ],
    }
    glb = compile_procedural_doc(grouped)
    assert _is_glb(glb)
    # Grouping is now ACTED ON: Group B compiles under blueprint_name="none" (raw
    # box, no topology) while Group A gets the full steel_stru blueprint, so the
    # geometry differs from the same doc compiled with no groups at all.
    assert len(glb) != len(compile_procedural_doc(_DOC))


def test_adapy_default_without_groups_is_unchanged():
    """A doc that never used groups compiles exactly as it always did —
    ``supports_grouping=True`` is additive, not a behaviour change for the
    common (ungrouped) case."""
    assert _is_glb(compile_procedural_doc(_DOC))


# ── Excel format, declared by the registration ───────────────────────


def test_builtins_declare_their_excel_format_through_their_specs():
    specs = {s["slug"]: s for s in procedural_engine_specs()}
    assert specs["adapy-default"]["supports_excel"] is True


def test_a_registration_carries_its_excel_handlers(monkeypatch):
    from ada.topo_model import engine_catalog

    monkeypatch.setattr(engine_catalog, "_ENGINE_CAPABILITY_REGISTRY", dict(engine_catalog._ENGINE_CAPABILITY_REGISTRY))
    register_procedural_engine_capabilities(
        "xl-engine",
        name="XL",
        entrypoint="xl.mod:compile",
        export_entrypoint="xl.mod:write_book",
        import_entrypoint="xl.mod:read_book",
        supports_excel=True,
    )
    spec = next(s for s in procedural_engine_specs() if s["slug"] == "xl-engine")
    assert spec["export_entrypoint"] == "xl.mod:write_book"
    assert spec["import_entrypoint"] == "xl.mod:read_book"
    assert spec["supports_excel"] is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"export_entrypoint": "no_colon"},
        {"import_entrypoint": "no_colon"},
        {"supports_excel": False, "export_entrypoint": "xl.mod:write_book"},
    ],
)
def test_a_registration_with_unusable_excel_arguments_is_refused(kwargs):
    with pytest.raises(ValueError):
        register_procedural_engine_capabilities("bad-xl", name="Bad", entrypoint="xl.mod:compile", **kwargs)


def test_supports_excel_false_in_a_manifest_means_no_excel_format():
    from ada.topo_model.engines import (
        EngineHasNoExcelFormat,
        engine_supports_excel,
        export_doc_to_xlsx,
        import_xlsx_to_doc,
    )

    manifest = {"kind": "server", "entrypoint": "xl.mod:compile", "supports_excel": False}
    assert engine_supports_excel("xl-engine", manifest) is False
    with pytest.raises(EngineHasNoExcelFormat):
        export_doc_to_xlsx("xl-engine", _DOC, name="m", manifest_doc=manifest)
    with pytest.raises(EngineHasNoExcelFormat):
        import_xlsx_to_doc("xl-engine", b"", manifest_doc=manifest)
    # Saying nothing keeps the Excel format an entrypoint has always implied.
    assert engine_supports_excel("xl-engine", {"kind": "server", "entrypoint": "xl.mod:compile"}) is True
    assert engine_supports_excel(None) is True and engine_supports_excel("adapy-default") is True
