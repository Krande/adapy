"""The wait for a framed, resting view that the browser tests compare pictures after, on a page that only
gives pictures."""

import io
import itertools

import pytest
from PIL import Image

from .test_render_backends import VIEWPORT, _until_framed_and_steady

BACKGROUND, MODEL = (40, 40, 40), (200, 200, 200)


def _picture(left: int, width: int) -> bytes:
    """The viewport with a model `width` pixels wide and 400 high."""
    image = Image.new("RGB", (VIEWPORT["width"], VIEWPORT["height"]), BACKGROUND)
    image.paste(MODEL, (left, 200, left + width, 600))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class _Page:
    def __init__(self, pictures):
        self.pictures = iter(pictures)

    async def screenshot(self, **_):
        return next(self.pictures)

    async def wait_for_timeout(self, _):
        pass


UNFRAMED, FRAMED, MOVED = _picture(600, 80), _picture(400, 400), _picture(410, 400)


async def test_waits_past_the_unframed_view_for_two_equal_pictures():
    page = _Page([UNFRAMED, UNFRAMED, FRAMED, MOVED, FRAMED, FRAMED, UNFRAMED])
    await _until_framed_and_steady(page)
    assert next(page.pictures) == UNFRAMED, "not all the pictures up to the two equal ones were looked at"


async def test_does_not_accept_a_still_view_that_is_not_framed():
    with pytest.raises(AssertionError, match="frame the model"):
        await _until_framed_and_steady(_Page(itertools.repeat(UNFRAMED)), seconds=0.2)


async def test_does_not_accept_a_view_that_never_comes_to_rest():
    with pytest.raises(AssertionError, match="never stopped changing"):
        await _until_framed_and_steady(_Page(itertools.cycle([FRAMED, MOVED])), seconds=5)
