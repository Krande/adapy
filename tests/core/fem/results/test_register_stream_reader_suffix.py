import pytest

from ada.fem.results.artefacts import (
    _STREAM_READERS,
    fea_artefact_extensions,
    is_fea_artefact_source,
    make_stream_reader,
    register_stream_reader,
)


class _Stub:
    def __init__(self, path):
        self.path = path


@pytest.mark.parametrize("given", ["odbx", "ODBX", ".OdbX", " .odbx "])
def test_suffix_is_normalised_to_lowercase_with_a_leading_dot(tmp_path, given):
    register_stream_reader(given, _Stub)
    try:
        assert ".odbx" in fea_artefact_extensions()
        assert given not in _STREAM_READERS or given == ".odbx"
        assert is_fea_artefact_source("model.odbx")
        assert isinstance(make_stream_reader(tmp_path / "RUN.ODBX"), _Stub)
    finally:
        _STREAM_READERS.pop(".odbx", None)


def test_an_empty_suffix_is_rejected():
    for bad in ("", ".", "  "):
        with pytest.raises(ValueError, match="empty suffix"):
            register_stream_reader(bad, _Stub)
