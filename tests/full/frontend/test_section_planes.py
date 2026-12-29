"""Section planes with FEA content on screen, on both render backends: a mesh without results and a result
can be cut like any model, from the panel's own buttons, and what is cut away stays away while the field,
the step and the deformation change.

The views look along an axis that lies in the plane, so the plane is the vertical line in the middle of
the page and whatever is drawn left of it should have been cut, however the model is deformed.
"""

import asyncio
import time

import pytest
from playwright.async_api import Page, async_playwright

from .test_render_backends import (
    CENTRE,
    NATIVE,
    _assert_drawing_with,
    _command,
    _count,
    _is_coloured,
    _is_model,
    _open_viewer,
    _pixels,
    _select_field,
    _show_result,
    _until,
)

WAYS = ["three", NATIVE]
NO_MODEL = "Load a model to add section planes."
# Two strips of the page, mirrored about its middle, clear of the panels at the left and the legend at the
# right (and of the plane's own outline between them).
LEFT = (510, 60, CENTRE[0] - 8, 780)
RIGHT = (CENTRE[0] + 8, 60, 2 * CENTRE[0] - 510, 780)
# A view is at rest when this many pictures in a row are the same, the first and the last at least this many
# seconds apart: well over the 150 ms after which the WebGPU viewport draws a view that has stopped moving
# with all its samples again (thin lines cover more pixels then than while it moves).
REST_PICTURES = 3
REST_SECONDS = 0.6


def _is_edge(px) -> bool:  # an element edge: a thin dark line, darker than the viewport's grey
    return max(px) < 45


async def _at_rest(page: Page, seconds: float = 40.0):
    """The page once both strips have stopped changing: the only kind of picture to compare with another."""
    deadline = time.monotonic() + seconds
    shown, same, since = None, 0, 0.0
    while time.monotonic() < deadline:
        asked = time.monotonic()
        image = await _pixels(page)
        strips = image.crop(LEFT).tobytes(), image.crop(RIGHT).tobytes()
        if strips != shown:
            shown, same, since = strips, 0, time.monotonic()
        same += 1
        if same >= REST_PICTURES and asked - since >= REST_SECONDS:
            return image
        await page.wait_for_timeout(100)
    raise AssertionError(f"the view did not come to rest in {seconds:.0f} s")


def _strips_of(image, predicate) -> tuple[int, int]:
    return _count(image.crop(LEFT), predicate), _count(image.crop(RIGHT), predicate)


async def _open_clip_panel(page: Page) -> None:
    await page.get_by_role("button", name="Scene info").first.click()
    for tab in ("View", "Clip"):
        await page.get_by_role("tab", name=tab, exact=True).first.click()
        await page.wait_for_timeout(300)


async def _open_file(page: Page, local_viewer, path) -> None:
    await asyncio.to_thread(local_viewer.put, path.name, path.read_bytes())

    async def opened():
        # (a file whose streaming files are still being made is refused until they are)
        return await asyncio.to_thread(local_viewer.open_in_tab, path.name)

    await _until(page, opened, f"{path.name} to be opened", seconds=60)


async def _drawn(page: Page, view_key: str, predicate, pixels: int) -> tuple[int, int]:
    """What each strip shows of the content, seen from `view_key`, once the view is at rest with the content
    on both sides of the middle."""

    async def both():
        await page.keyboard.press(view_key)
        strips = _strips_of(await _at_rest(page), predicate)
        return strips if min(strips) > pixels else None

    return await _until(page, both, "the content to be drawn on both sides of the middle", seconds=40)


async def _add_x_plane(page: Page, at: str) -> None:
    """The panel's + X, which has to be offered, puts a plane through the middle of the model: x = `at`."""
    button = page.get_by_role("button", name="+ X", exact=True)
    assert await page.get_by_text(NO_MODEL).count() == 0, "the panel asks for a model with one on screen"
    assert await button.is_enabled(), "no plane can be added with a model on screen"
    await button.click()
    assert await page.get_by_text("X =").locator("xpath=..").locator("input").input_value() == at
    # its outline and arrow lie over the model
    await page.get_by_label("Show gizmo").uncheck()
    await page.mouse.move(*CENTRE)


async def _assert_cut(page: Page, what: str, predicate, whole: tuple[int, int] | None = None, least: int = 1000):
    """Nothing is left of the plane, and right of it the content is drawn (as it was, given `whole`)."""
    _assert_cut_in(await _at_rest(page), what, predicate, whole, least)


def _assert_cut_in(image, what: str, predicate, whole: tuple[int, int] | None = None, least: int = 1000) -> None:
    left, right = _strips_of(image, predicate)
    assert left < 0.01 * max(right, least), f"{what}: {left} pixels are drawn on the side that is cut away"
    assert right > least, f"{what}: only {right} pixels are drawn on the side that is kept"
    if whole:
        assert abs(right - whole[1]) < 0.1 * whole[1], f"{what}: the kept side went from {whole[1]} to {right} pixels"


async def _assert_result_cut(page: Page, what: str, whole: tuple[int, int] | None = None, edges: int = 200) -> bytes:
    """The painted faces and the element edges are cut, both in one picture; its kept side. `edges`: the
    fewest pixels of the edges there, fewer where the deformation slants them and they are drawn softer."""
    image = await _at_rest(page)
    _assert_cut_in(image, f"{what}, the faces", _is_coloured, whole)
    _assert_cut_in(image, f"{what}, the element edges", _is_edge, least=edges)
    return image.crop(RIGHT).tobytes()


@pytest.mark.parametrize("backend", WAYS)
async def test_a_mesh_without_results_is_cut_from_the_panel(local_viewer, backend, fem_files):
    """The panel asks for a model over an empty scene and offers planes once a FEA mesh is on it; the first
    one goes through its middle and takes half of it away. With the mesh gone it asks for a model again."""
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _open_clip_panel(page)
            assert await page.get_by_text(NO_MODEL).count() == 1, "nothing is said over an empty scene"
            assert await page.get_by_role("button", name="+ X", exact=True).is_disabled()

            await _open_file(page, local_viewer, fem_files / "sesam/genie_supports_all_kinds_T1.FEM")
            whole = await _drawn(page, "Alt+1", _is_model, 1500)
            await _add_x_plane(page, "2")
            await _assert_cut(page, f"{backend}: the mesh", _is_model, whole)
            await _assert_drawing_with(page, backend, state)

            await page.get_by_role("button", name="Remove all", exact=True).click()

            async def asks_again():
                return await page.get_by_text(NO_MODEL).count() == 1

            await _until(page, asks_again, "the panel to ask for a model again")
            assert await page.get_by_role("button", name="+ X", exact=True).is_disabled()
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", WAYS)
async def test_a_result_stays_cut_while_it_moves(local_viewer, backend, fem_files):
    """A plane through a result cuts its faces and element edges, and goes on doing so at another step, with
    a larger deformation, and wherever playing takes it."""
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _open_clip_panel(page)
            result_file = fem_files / "cantilever/sesam/eigen/shell/EIGEN_SHELL_CANTILEVER_SESAMR1.SIF"
            await _open_file(page, local_viewer, result_file)
            whole = await _drawn(page, "Alt+3", _is_coloured, 5000)
            edges = _strips_of(await _pixels(page), _is_edge)
            assert min(edges) > 200, f"{backend}: the element edges are not drawn ({edges})"
            await _add_x_plane(page, "1.5")
            before = await _assert_result_cut(page, backend, whole)

            # another step, and a deformation that takes the kept half well out of the undeformed box
            steps = page.locator("select").filter(has=page.locator("option", has_text="1/20")).first
            await steps.select_option(index=1)
            await page.get_by_label("Deformation scale").fill("5")
            await page.keyboard.press("Enter")

            async def moved():
                return (await _pixels(page)).crop(RIGHT).tobytes() != before

            await _until(page, moved, f"{backend}: the next step to be drawn")
            places = {await _assert_result_cut(page, f"{backend}: another step, deformed", edges=40)}

            # Playing: cut wherever it is paused. The pictures are of the paused result, as the software
            # renderer can keep a page that never stops drawing from giving one.
            await page.evaluate("document.activeElement.blur()")
            for stop in range(3):
                await _command(page, "Play / pause results")
                await _command(page, "Play / pause results")
                places.add(await _assert_result_cut(page, f"{backend}: played, stop {stop}", edges=40))
            assert len(places) > 2, f"{backend}: playing did not move the result ({len(places)} distinct pictures)"
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", WAYS)
async def test_a_result_that_arrives_later_is_cut(local_viewer, backend, fem_files):
    """A result opened in the place of another while a plane exists is cut as it arrives, and in element
    fields and result points, whose drawing is made again."""
    cantilever = fem_files / "cantilever"
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _open_clip_panel(page)
            await _show_result(page, local_viewer, cantilever / "calculix/static_shell_cantilever_calculix.frd")
            await _drawn(page, "Alt+3", _is_coloured, 1500)
            await _add_x_plane(page, "1.5")
            await _assert_cut(page, f"{backend}: the first result", _is_coloured)

            await _open_file(page, local_viewer, cantilever / "sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIF")
            points = "sesam.resultpoints.g_stress"

            async def replaced():
                return await page.locator(f"option[value='{points}']").count() > 0

            await _until(page, replaced, f"{backend}: the second result to be opened", seconds=40)
            await page.keyboard.press("Alt+3")
            await _assert_result_cut(page, f"{backend}: a result that arrived later")
            for field in ("sesam.element_average.g_stress", points):
                await _select_field(page, field)
                await _assert_result_cut(page, f"{backend}: {field}")
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", WAYS)
async def test_a_result_of_lines_only_is_cut(local_viewer, backend, fem_files):
    """Beam elements drawn as coloured lines are a model like any other, and are cut like one."""
    if backend == "three":
        pytest.skip("the three.js viewport's loader does not open a result made of line elements only")
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _open_clip_panel(page)
            result_file = fem_files / "cantilever/sesam/static/line/STATIC_LINE_CANTILEVER_SESAMR1.SIF"
            await _open_file(page, local_viewer, result_file)
            await _select_field(page, "sesam.element_average.b_stress")
            whole = await _drawn(page, "Alt+3", _is_coloured, 100)
            await _add_x_plane(page, "1.5")
            await _assert_cut(page, f"{backend}: the lines", _is_coloured, whole, least=100)
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()
