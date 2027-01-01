"""Edge smoothing (MSAA) of the WebGPU viewport: switched off, the picture at rest is the smoothed one but for
its edges -- with section planes, filled caps, a selection's outline, see-through parts and a FEA result -- the
GPU refuses nothing, and a view at rest draws no frames.
"""

import asyncio

from PIL import ImageChops, ImageFilter
from playwright.async_api import Page, async_playwright

import ada
from ada.visit.colors import Color

from .test_render_backends import (
    CENTRE,
    MIDDLE,
    NATIVE,
    _assert_drawing_with,
    _click,
    _command,
    _count,
    _is_coloured,
    _is_model,
    _is_selected,
    _open_viewer,
    _pixels,
    _until,
)
from .test_section_planes import (
    DRAWING,
    WATCH_DRAWING,
    _add_x_plane,
    _open_clip_panel,
    _open_file,
)

SMOOTHING = "WebGPU viewport: edge smoothing (MSAA): "
# Smoothing changes a pixel by more than this only along an edge, and an edge is no wider than this many pixels
# (odd): thin lines stand beside the faces they bound.
DIFFERS, EDGE_WIDTH = 24, 5

# The view starts with smoothing off. What the GPU refuses is kept, and the samples of the last target made.
WATCH_GPU = """(() => {
    if (!localStorage.getItem('ada-perf'))
        localStorage.setItem('ada-perf', JSON.stringify({state: {nativeMsaa: 'off'}, version: 4}));
    const gpu = window.__gpu = {errors: [], smoothed: 0};
    if (!window.GPUAdapter) return;
    const requestDevice = GPUAdapter.prototype.requestDevice;
    GPUAdapter.prototype.requestDevice = async function (...args) {
        const device = await requestDevice.apply(this, args);
        device.addEventListener('uncapturederror', (e) => gpu.errors.push(e.error.message));
        return device;
    };
    const createTexture = GPUDevice.prototype.createTexture;
    GPUDevice.prototype.createTexture = function (what) {
        if (what.sampleCount === 4) gpu.smoothed++;
        return createTexture.call(this, what);
    };
})();"""


async def _open(playwright, local_viewer):
    return await _open_viewer(playwright, local_viewer, NATIVE, init_script=WATCH_DRAWING + WATCH_GPU)


async def _rest(page: Page) -> None:
    """Wait until nothing was drawn for a second: longer than the view takes to be smoothed after a move."""

    async def rested():
        seen = await page.evaluate(DRAWING)
        return seen["result"] != "playing" and seen["now"] - seen["changedAt"] > 1000

    await _until(page, rested, "the view to come to rest", seconds=40)


async def _smoothing(page: Page, choice: str):
    """The view at rest under `choice`, clear of the panels beside it."""
    await _command(page, SMOOTHING + choice)
    await page.mouse.move(*CENTRE)
    await _rest(page)
    return (await _pixels(page)).crop(MIDDLE)


async def _assert_only_edges_differ(page: Page, what: str) -> None:
    """Off and smoothed at rest are one picture but for lines too narrow to hold a square of EDGE_WIDTH."""
    smooth = await _smoothing(page, "When still")
    jagged = await _smoothing(page, "Off")
    differs = ImageChops.difference(smooth, jagged).convert("L").point(lambda v: 255 if v > DIFFERS else 0)
    assert differs.getbbox(), f"{what}: smoothing made no difference"
    wide = differs.filter(ImageFilter.MinFilter(EDGE_WIDTH)).getbbox()
    assert wide is None, f"{what}: the two pictures differ by more than edges, at {wide}"
    errors = await page.evaluate("window.__gpu.errors")
    assert errors == [], f"{what}: the GPU refused what was drawn"


async def _drag(page: Page, meanwhile=None) -> None:
    """Turn the view and back, with `meanwhile` done half way, the pointer still down."""
    x, y = CENTRE
    await page.mouse.move(x, y)
    await page.mouse.down()
    for i in range(1, 6):
        await page.mouse.move(x + 8 * i, y)
    if meanwhile:
        await meanwhile()
    for i in range(4, -1, -1):
        await page.mouse.move(x + 8 * i, y)
    await page.mouse.up()


def _model() -> ada.Assembly:
    p = ada.Part("demo")
    p.add_plate(ada.Plate("deck", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.02))
    p.add_shape(ada.PrimBox("box", (1.5, 0.5, 0.02), (2.5, 1.5, 1.0)))
    p.add_shape(ada.PrimBox("glass", (3.0, 0.5, 0.02), (3.6, 1.5, 0.8), color=Color(0.2, 0.7, 0.3, opacity=0.4)))
    return ada.Assembly("a") / p


async def test_smoothing_off_draws_a_cut_model_as_smoothing_does_but_for_the_edges(local_viewer):
    async with async_playwright() as playwright:
        browser, page, state = await _open(playwright, local_viewer)
        try:
            await asyncio.to_thread(lambda: _model().show())

            async def framed():
                return _count(await _pixels(page), _is_model) > 50000

            await _until(page, framed, "the model to be framed")
            await _rest(page)
            assert await page.evaluate("window.__gpu.smoothed") == 0, "smoothing is off, and a smoothed target was made"

            # at rest nothing is drawn (the settling frame of a smoothed view would come every 150 ms)
            await _drag(page)
            await _rest(page)
            drawn = (await page.evaluate(DRAWING))["changedAt"]
            await page.wait_for_timeout(2000)
            assert (await page.evaluate(DRAWING))["changedAt"] == drawn, "a view at rest was drawn again"

            await _assert_only_edges_differ(page, "the model")

            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000, "the box is not selected"
            await _assert_only_edges_differ(page, "a selection with its outline")

            await _command(page, "Section plane X")
            await _assert_only_edges_differ(page, "a plane with caps")
            await _open_clip_panel(page)
            caps = page.locator("label", has_text="Fill section cut").locator("input")
            for on in (False, True):
                await _drag(page, meanwhile=lambda: caps.evaluate("(box) => box.click()"))
                assert await caps.is_checked() == on
                await _assert_only_edges_differ(page, f"a plane, caps {'on' if on else 'off'} on the move")
            await page.get_by_role("button", name="+ Y", exact=True).click()
            await _assert_only_edges_differ(page, "two planes")
            await page.get_by_role("button", name="Clear all", exact=True).click()
            await page.set_viewport_size({"width": 1180, "height": 760})
            await _assert_only_edges_differ(page, "planes removed, in a window of another size")
            await _assert_drawing_with(page, NATIVE, state)
        finally:
            await browser.close()


async def test_smoothing_off_draws_a_cut_result_as_smoothing_does_but_for_the_edges(local_viewer, fem_files):
    async with async_playwright() as playwright:
        browser, page, state = await _open(playwright, local_viewer)
        try:
            await _open_clip_panel(page)
            result_file = fem_files / "cantilever/sesam/eigen/shell/EIGEN_SHELL_CANTILEVER_SESAMR1.SIF"
            await _open_file(page, local_viewer, result_file)

            async def painted():
                return _count(await _pixels(page), _is_coloured) > 5000

            await _until(page, painted, "the result to be painted", seconds=40)
            await _rest(page)
            await _assert_only_edges_differ(page, "a result")
            await _add_x_plane(page, "1.5")
            await _assert_only_edges_differ(page, "a result with a plane")
            await _drag(page)
            await _assert_only_edges_differ(page, "a result with a plane, after a move")
            await _assert_drawing_with(page, NATIVE, state)
        finally:
            await browser.close()
