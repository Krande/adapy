import pytest

from ada.fem.formats.general import FEATypes, get_fem_converters, get_fem_imports


def test_unknown_fem_format_raises_listing_valid_values():
    with pytest.raises(ValueError, match="abaqs") as exc:
        get_fem_converters("m.fem", "abaqs", "default")
    assert "abaqus" in str(exc.value) and "sesam" in str(exc.value)


def test_unknown_fem_converter_raises_listing_valid_values():
    with pytest.raises(ValueError, match="nope") as exc:
        get_fem_converters("m.fem", "sesam", "nope")
    assert "default" in str(exc.value) and "meshio" in str(exc.value)


def test_none_format_is_inferred_from_the_suffix():
    importer, _ = get_fem_converters("m.fem", None, "default")
    assert importer is get_fem_imports()[FEATypes.SESAM]


def test_known_format_strings_are_case_insensitive():
    importer, _ = get_fem_converters("m.xyz", "Abaqus", "Default")
    assert importer is get_fem_imports()[FEATypes.ABAQUS]


def test_from_fem_does_not_fall_back_to_the_suffix_for_a_mistyped_format(tmp_path):
    import ada

    f = tmp_path / "m.fem"
    f.write_text("")
    with pytest.raises(ValueError, match="abaqs"):
        ada.from_fem(f, fem_format="abaqs")
