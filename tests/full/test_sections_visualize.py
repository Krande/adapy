import pytest

from ada import Section


@pytest.mark.parametrize(
    "sec_str", ["BG800x400x30x40", "IG800x400x30x40", "HP180x10", "TUB200x10", "UNP200x10", "CIRC200"]
)
def test_section_shows_as_html(sec_str):
    sec = Section("MySec", from_str=sec_str)
    html_str = sec.show(return_as_html_str=True)
    assert html_str is not None
