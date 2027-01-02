"""The viewer's everyday scenarios on each render backend: three.js (WebGL), and the adacpp WebGPU renderer
in its own viewport, which has no three.js and makes no WebGL context.

Every leg checks WHICH viewport is drawing (the viewer publishes it on the document element), so a
WebGPU leg cannot pass by silently falling back to three.js. What is asserted is what a user sees: pixels
of the page, not internals. Chromium's software adapter is enough for WebGPU; a browser that offers no
adapter at all skips the WebGPU legs with that reason.
"""

import asyncio
import io
import time

import pytest
from PIL import Image
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

import ada

from ._browser_record import watch_page
from ._live import add_model, capture_console, wait_for_tab

# WebGPU in headless Chromium, with or without a GPU in the machine: Vulkan on the bundled software
# implementation (SwiftShader). Without `--use-vulkan=swiftshader` a machine with no GPU (a CI runner)
# still offers an adapter, but the device is destroyed right after its first frame.
CHROMIUM_ARGS = [
    "--enable-unsafe-webgpu",
    "--enable-features=Vulkan",
    "--use-angle=swiftshader",
    "--use-vulkan=swiftshader",
]
VIEWPORT = {"width": 1280, "height": 800}
SCREENSHOT_TIMEOUT_MS = 60000
CENTRE = (VIEWPORT["width"] // 2, VIEWPORT["height"] // 2)

# The three.js-free viewport, drawn by the adacpp WebGPU renderer: a different viewport, with its own state.
NATIVE = "native"
# The scenarios written against the three.js viewport alone.
BACKENDS = ["three"]
# A leg's `?renderer=` value -> the state the three.js-free viewport must report while that leg draws.
NATIVE_STATE = {"three": "off", NATIVE: "active"}
# and the render backend the viewer stores for it (src/frontend/src/state/perfStore.ts).
STORED = {"three": "three", NATIVE: "adacpp-native"}

HAS_ADAPTER = "async () => !!navigator.gpu && !!(await navigator.gpu.requestAdapter())"


def _model() -> ada.Assembly:
    p = ada.Part("demo")
    p.add_plate(ada.Plate("deck", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.02))
    p.add_shape(ada.PrimBox("box", (1.5, 0.5, 0.02), (2.5, 1.5, 1.0)))
    return ada.Assembly("a") / p


async def _pixels(page: Page) -> Image.Image:
    # A software-rendered page on a loaded runner can take a while to give a frame: twice Playwright's
    # 30 s, and no caret or CSS animation to wait out.
    shot = await page.screenshot(animations="disabled", caret="hide", timeout=SCREENSHOT_TIMEOUT_MS)
    return Image.open(io.BytesIO(shot)).convert("RGB")


def _count(image: Image.Image, predicate) -> int:
    # By colour, not by pixel: a page has a few hundred distinct colours and a million pixels.
    return sum(n for n, colour in image.getcolors(maxcolors=image.width * image.height) if predicate(colour))


def _is_selected(px) -> bool:  # the selection's fill, #2f80ff in any light: told from the page's other blues by hue
    r, g, b = px
    return b > 150 and 0.16 * b < r < 0.25 * b and 0.45 * b < g < 0.55 * b


def _is_background(px) -> bool:  # the viewport's dark grey
    return max(px) < 80 and max(px) - min(px) < 12


def _is_model(px) -> bool:  # the default light grey of an unpainted model, against the dark background
    return min(px) > 150 and max(px) - min(px) < 25


def _is_coloured(px) -> bool:  # a result colour map: clearly not grey
    return max(px) - min(px) > 70


async def _viewport_ready(page: Page, empty_pixels: int = 500000) -> bool:
    return _count(await _pixels(page), _is_background) > empty_pixels


async def _model_on_screen(page: Page) -> bool:
    """The model against the viewport's background: not the blank page before the viewer has started."""
    image = await _pixels(page)
    return _count(image, _is_model) > 20000 and _count(image, _is_background) > 200000


async def _command(page: Page, label: str) -> None:
    """Run a command the way a user does: the palette (Ctrl+K), its label, Enter."""
    await page.keyboard.press("Control+k")
    await page.wait_for_timeout(300)
    await page.keyboard.type(label)
    await page.wait_for_timeout(400)
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(700)


async def _click(page: Page, x: int, y: int) -> None:
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.up()
    await page.wait_for_timeout(1000)


async def _until(page: Page, check, what: str, seconds: float = 20.0):
    """``check()`` once it is truthy, asking every half second for ``seconds`` of wall clock.

    A check that times out itself (a screenshot of a page busy redrawing) is "not yet", not a failure:
    the page is still working on what is waited for.
    """
    deadline = time.monotonic() + seconds
    last_error = None
    while True:
        try:
            value = await check()
        except PlaywrightTimeoutError as exc:
            value, last_error = None, exc
        if value:
            return value
        if time.monotonic() >= deadline:
            break
        await page.wait_for_timeout(500)
    why = f" (last check timed out: {last_error})" if last_error else ""
    raise AssertionError(f"timed out waiting for {what}{why}")


async def _steady(page: Page, box: tuple[int, int, int, int], seconds: float = 20.0) -> Image.Image:
    """The page once the part of it in `box` is the same in two pictures half a second apart."""
    before = await _pixels(page)
    for _ in range(int(seconds / 0.5)):
        await page.wait_for_timeout(500)
        now = await _pixels(page)
        if now.crop(box).tobytes() == before.crop(box).tobytes():
            return now
        before = now
    raise AssertionError("the picture never stopped changing")


# Framed, `_model()` and `_row_of_boxes()` are over 90,000 model pixels of the page (a selection box tints
# some of them); drawn from the camera the viewport starts with, under 40,000.
FRAMED_MODEL_PIXELS = 70000
# The middle of the viewport, where the model is: clear of the toolbars and status chips.
MIDDLE = (300, 130, 1100, 700)


async def _until_framed_and_steady(page: Page, seconds: float = 20.0) -> None:
    """Wait until the camera has framed the model and the view has come to rest.

    `_model_on_screen` also accepts the model as first drawn, before the camera has framed it (the three.js
    viewport frames an animation frame later), so a fixed wait can end on either side of the framing. Two
    equal pictures alone are not enough: both can show the unframed view. The framing is told by the size
    of the model on the page, which either viewport shows.
    """

    async def framed():
        return _count(await _pixels(page), _is_model) > FRAMED_MODEL_PIXELS

    await _until(page, framed, "the camera to frame the model", seconds)
    await _steady(page, MIDDLE, seconds)


# The look the pixel thresholds here are measured under: the lights at brightness 1 and FEA results
# drawn flat. Stored as version 2 of the appearance settings, so a viewer bundle of either version
# starts from it: version 2's own defaults are brightness 0.5 with shaded results, and version 1's
# were these (a version-1 bundle reads no settings of another version and keeps its defaults).
# Only when nothing is stored: a test's own settings, and a reload's, stand.
BASE_LOOK = """if (!localStorage.getItem('ada-appearance')) localStorage.setItem('ada-appearance',
    JSON.stringify({state: {brightness: 1, shadeResults: false}, version: 2}));"""


async def _open_viewer(
    playwright, local_viewer, backend: str, init_script: str | None = None, empty_pixels: int = 500000
):
    """A viewer page on `backend`, on the local viewer; skips when WebGPU has no adapter here.
    `init_script` runs in the page before the viewer starts (stored settings); `empty_pixels` is how much
    of the page the empty viewport shows (less in a UI with panels docked around it)."""
    state = NATIVE_STATE[backend]
    browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
    page = await browser.new_page(viewport=VIEWPORT)
    console = capture_console(page)
    await watch_page(page)
    await page.add_init_script(BASE_LOOK)
    if init_script:
        await page.add_init_script(init_script)
    await page.goto(f"{local_viewer.url()}&renderer={backend}", timeout=30000)
    if backend != "three" and not await page.evaluate(HAS_ADAPTER):
        await browser.close()
        pytest.skip("this Chromium offers no WebGPU adapter")
    await _until_ready_for_a_scene(page, local_viewer, empty_pixels, f"the {backend} viewer", console)
    return browser, page, state


async def _until_ready_for_a_scene(
    page: Page, local_viewer, empty_pixels: int = 500000, what: str = "the viewer", console: list[str] | None = None
) -> None:
    """Wait until the viewer tab has registered for viewer control and its viewport is up: after it opens,
    and again after a reload, whose page has to register anew before a model sent to it reaches it. `what`
    names the page in a timeout's message, which `console` (the page's, `capture_console`) follows."""
    await asyncio.to_thread(wait_for_tab, local_viewer, console or [])
    # Registered is not yet ready for a scene: the viewport (grid, gizmo) has to be drawn.
    await _until(page, lambda: _viewport_ready(page, empty_pixels), "the empty viewport")


STORED_BACKEND = "JSON.parse(localStorage.getItem('ada-perf') || '{}').state?.renderBackend"


async def _assert_backend(page: Page, backend: str, state: str) -> None:
    """The viewport on screen is the one asked for. The viewer publishes the three.js-free viewport's
    state on the document element: "active" while it draws, "off" while the three.js viewport does, and
    "failed" when it could not start and the three.js viewport was shown in its place. So a WebGPU leg
    cannot pass by falling back to three.js, and a three.js leg cannot pass on WebGPU."""

    async def settled():
        got = await page.evaluate("document.documentElement.dataset.nativeViewport")
        return got if got in ("off", "active", "failed") else None

    got = await _until(page, settled, "the viewport to settle")
    reason = await page.evaluate("document.documentElement.dataset.nativeViewportError || ''")
    assert got == state, f"{backend}: the three.js-free viewport is {got!r} ({reason}), expected {state!r}"
    stored = await page.evaluate(STORED_BACKEND)
    assert stored == STORED[backend], f"{backend}: the viewer's stored render backend is {stored!r}"
    contexts = await page.evaluate("window.__webglContexts")
    if backend == NATIVE:
        assert contexts == 0, "the three.js-free viewport created a WebGL context"
    else:
        assert contexts > 0, "the three.js viewport made no WebGL context"


@pytest.mark.parametrize("backend", BACKENDS)
async def test_load_select_hide_section_and_pick(local_viewer, backend):
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            # Off the event loop: show() talks to the local viewer synchronously, and the page needs
            # the loop to answer it.
            await asyncio.to_thread(lambda: _model().show())

            # load: the model is on screen, drawn by the backend asked for
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            await _assert_backend(page, backend, state)
            loaded = _count(await _pixels(page), _is_model)

            # pick + select: a click on the box in the middle of the view highlights it
            await _click(page, *CENTRE)
            selected = _count(await _pixels(page), _is_selected)
            assert selected > 3000, f"{backend}: clicking the box selected nothing ({selected} highlighted pixels)"

            # hide: the selection goes, and with it the highlight
            await _command(page, "Hide selected")
            image = await _pixels(page)
            assert _count(image, _is_selected) < 50, f"{backend}: the hidden box is still highlighted"

            await _command(page, "Show all")
            restored = _count(await _pixels(page), _is_model)
            assert abs(restored - loaded) < 0.05 * loaded, f"{backend}: Show all did not bring the model back"

            # section: a plane through the model removes about half of it from view
            await _command(page, "Section plane X")
            cut = _count(await _pixels(page), _is_model)
            assert (
                0.2 * loaded < cut < 0.85 * loaded
            ), f"{backend}: the section plane cut {loaded} -> {cut} model pixels"
            await _command(page, "Remove section planes")

            # a click on the background selects nothing
            await _click(page, 60, VIEWPORT["height"] - 60)
            assert _count(await _pixels(page), _is_selected) < 50
            await _assert_backend(page, backend, state)  # still the same renderer after all of that
        finally:
            await browser.close()


# The name the tests that run on both viewports call it by.
_assert_drawing_with = _assert_backend


@pytest.mark.parametrize("backend", [*BACKENDS, NATIVE])
async def test_fea_field_and_warp_playback(local_viewer, backend, fem_files):
    result_file = fem_files / "cantilever/calculix/eigen_shell_cantilever_calculix.frd"
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            result = ada.from_fem_res(result_file)
            await asyncio.to_thread(lambda: result.show())

            # field: the result is painted with a colour map
            async def coloured():
                return _count(await _pixels(page), _is_coloured) > 5000

            await _until(page, coloured, "the result field to be painted", seconds=40)
            await _assert_drawing_with(page, backend, state)

            # warp playback: the mode shape moves, so frames differ while it plays
            still = (await _pixels(page)).tobytes()
            await _command(page, "Play / pause results")
            frames = set()
            for _ in range(8):
                await page.wait_for_timeout(250)
                frames.add((await _pixels(page)).tobytes())
            assert len(frames) > 2, f"{backend}: the warp did not animate ({len(frames)} distinct frames)"
            await _command(page, "Play / pause results")
            assert still  # the still frame was captured before playback started

            # step: stopped, the shape is undeformed; the next mode is another picture
            await _command(page, "Stop results")
            stopped = (await _pixels(page)).tobytes()
            await _command(page, "Next result step")

            async def stepped():
                return (await _pixels(page)).tobytes() != stopped

            await _until(page, stepped, f"{backend}: the next result step to be drawn")

            # legend: the scale the colours are read against is on screen
            assert await page.get_by_text("Range: shown elements").count() >= 1, f"{backend}: no colour legend"
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


async def test_three_free_viewport_draws_without_webgl(local_viewer):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, NATIVE)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"
            assert (
                await page.evaluate("window.__webglContexts") == 0
            ), "the three.js-free viewport created a WebGL context"
            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000
            assert await page.evaluate("window.__webglContexts") == 0, "drawing the selection made a WebGL context"
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_scene_tree_and_object_info_follow_whichever_viewport_is_on_screen(local_viewer, backend):
    """The viewer's own Scene tree and object info, not a second set for the three.js-free viewport:
    the tree lists the model, a click in 3D selects its row and names the object, and a click on a row
    selects in 3D."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            await _command(page, "Selection tree")
            rows = page.get_by_role("treeitem")

            async def listed():
                return await rows.count() >= 1

            await _until(page, listed, "the Scene tree to list the model")

            # 3D -> tree and info: a click on the box selects its row
            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000, f"{backend}: the click selected nothing"

            async def box_row_selected():
                selected = page.locator("[role=treeitem][aria-selected=true]")
                return await selected.count() == 1 and "box" in (await selected.first.inner_text())

            await _until(page, box_row_selected, f"{backend}: the box's row to be selected in the tree")

            # tree -> 3D: the deck's row selects the deck, which is larger on screen than the box
            box_pixels = _count(await _pixels(page), _is_selected)
            await rows.filter(has_text="deck").first.click()
            await page.wait_for_timeout(1000)
            deck_pixels = _count(await _pixels(page), _is_selected)
            assert (
                deck_pixels > 3000 and deck_pixels != box_pixels
            ), f"{backend}: clicking the deck's row left {deck_pixels} selected pixels (box: {box_pixels})"
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_commands_and_keys_reach_whichever_viewport_is_on_screen(local_viewer, backend):
    """Hide, show all and the camera, from the palette and from the keyboard: one set of commands and
    keys, answered by the three.js viewport and by the three.js-free one."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            if backend == NATIVE:
                assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"
            loaded = _count(await _pixels(page), _is_model)

            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000, f"{backend}: the click selected nothing"

            # palette: hide the selection, then bring everything back
            await _command(page, "Hide selected")
            image = await _pixels(page)
            assert _count(image, _is_selected) < 50, f"{backend}: the hidden box is still highlighted"
            hidden = _count(image, _is_model)
            await _command(page, "Show all")
            assert _count(await _pixels(page), _is_model) > hidden, f"{backend}: Show all brought nothing back"

            # keyboard: the same two, by their keys
            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000
            await page.keyboard.press("Shift+H")
            await page.wait_for_timeout(700)
            assert _count(await _pixels(page), _is_selected) < 50, f"{backend}: Shift+H hid nothing"
            await page.keyboard.press("Shift+U")
            await page.wait_for_timeout(700)

            # fit selection: the selected box fills more of the view than it did
            await _click(page, *CENTRE)
            before = _count(await _pixels(page), _is_selected)
            assert before > 3000
            await _command(page, "Fit selection")
            await page.wait_for_timeout(1200)
            framed = _count(await _pixels(page), _is_selected)
            assert framed > 1.5 * before, f"{backend}: Fit selection took the box from {before} to {framed} pixels"
            await _command(page, "Clear selection")

            # section: a plane through the model removes part of it from view; removing it restores it
            await _command(page, "Fit all")
            await page.wait_for_timeout(1200)
            whole = _count(await _pixels(page), _is_model)
            await _command(page, "Section plane X")
            cut = _count(await _pixels(page), _is_model)
            assert 0.2 * whole < cut < 0.85 * whole, f"{backend}: the section plane cut {whole} -> {cut} model pixels"
            if backend == NATIVE:
                # the plane's handle: its arrow starts at the model's centre, which Fit all put mid-screen;
                # dragging it along the arrow moves the cut
                await page.mouse.move(*CENTRE)
                await page.mouse.down()
                await page.mouse.move(CENTRE[0] + 40, CENTRE[1] - 20, steps=4)
                await page.mouse.move(CENTRE[0] + 80, CENTRE[1] - 40, steps=4)
                await page.mouse.up()
                await page.wait_for_timeout(700)
                moved = _count(await _pixels(page), _is_model)
                assert abs(moved - cut) > 0.05 * cut, f"dragging the plane's arrow left the cut at {cut} -> {moved}"
                assert _count(await _pixels(page), _is_selected) < 50, "the drag on the arrow selected something"
            await _command(page, "Remove section planes")
            restored = _count(await _pixels(page), _is_model)
            assert abs(restored - whole) < 0.05 * whole, f"{backend}: removing the plane left {restored} of {whole}"

            # camera: a named view and a key step each change the picture; fit all brings the model back
            async def changes(act, what: str) -> None:
                before = (await _pixels(page)).tobytes()
                await act()
                await page.wait_for_timeout(1200)
                assert (await _pixels(page)).tobytes() != before, f"{backend}: {what} changed nothing"

            await changes(lambda: _command(page, "Top view"), "the top view")
            await changes(lambda: page.keyboard.press("Control+ArrowLeft"), "Ctrl+Left (orbit)")
            await changes(lambda: page.keyboard.press("Control+Shift+ArrowUp"), "Ctrl+Shift+Up (pan)")
            await changes(lambda: page.keyboard.press("Alt+3"), "Alt+3 (the front view)")
            if backend == NATIVE:
                # the orientation gizmo in the corner: an axis end looks at the model from there
                await changes(
                    lambda: page.get_by_role("button", name="View from Z", exact=True).click(),
                    "the orientation gizmo's Z",
                )
            await _command(page, "Fit all")
            await page.wait_for_timeout(1200)
            fitted = _count(await _pixels(page), _is_model)
            assert fitted > 0.2 * loaded, f"{backend}: Fit all left {fitted} model pixels of {loaded}"
        finally:
            await browser.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open regression, cause read but not confirmed in a browser: every change of the loaded sources is "
        "one undo entry (utils/scene/modelHistory.ts bindModelHistory), and open_file(replace=True) clears "
        "the scene with a full clearScene (services/viewerControl/realDeps.ts openFile) and then loads, "
        "so a removal and a load of the same key sit on top of the hide and the first Ctrl+Z undoes the load."
    ),
)
async def test_undo_reaches_past_a_model_shown_again_on_the_three_free_viewport(local_viewer):
    """A model that replaces the scene keeps the undo history, and a step taken before it works in the
    model that is on screen again: a step names a model by where it came from, not by one load of it."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, NATIVE)
        try:

            async def show() -> None:
                await asyncio.to_thread(lambda: _model().show())

            await show()
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"
            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000, "the click selected nothing"
            await page.keyboard.press("Shift+H")
            await page.wait_for_timeout(700)
            image = await _pixels(page)
            assert _count(image, _is_selected) < 50, "Shift+H hid nothing"
            hidden = _count(image, _is_model)

            # the same model again: it replaces the scene, and comes whole
            await show()

            async def whole():
                return _count(await _pixels(page), _is_model) > hidden

            await _until(page, whole, "the model shown again to be drawn whole")
            assert _count(await _pixels(page), _is_selected) < 50

            # undo the hide: the box of the model on screen now is selected, as it was before the hide
            await page.keyboard.press("Control+z")
            await page.wait_for_timeout(700)
            assert _count(await _pixels(page), _is_selected) > 3000, "undo did not reach the step before the load"
            # undo the click, then redo both: the box is hidden in the model on screen now
            await page.keyboard.press("Control+z")
            await page.wait_for_timeout(700)
            assert _count(await _pixels(page), _is_selected) < 50, "undo left the box selected"
            await page.keyboard.press("Control+y")
            await page.keyboard.press("Control+y")
            await page.wait_for_timeout(700)
            image = await _pixels(page)
            assert _count(image, _is_selected) < 50, "redo left the box selected"
            assert abs(_count(image, _is_model) - hidden) < 0.05 * hidden, "redo did not hide the box again"
        finally:
            await browser.close()


def _is_label(px) -> bool:  # a name label's amber text and border: no model, selection or toolbar colour
    return px[0] > 200 and px[1] > 150 and px[2] < 170 and px[0] - px[2] > 70


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_name_labels_are_drawn_by_whichever_viewport_is_on_screen(local_viewer, backend):
    """One switch, "Object names", labels the selected object on the three.js viewport and on the
    three.js-free one: the label appears over the selection, follows it, and goes when switched off."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            if backend == NATIVE:
                assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"

            await _click(page, *CENTRE)
            assert _count(await _pixels(page), _is_selected) > 3000, f"{backend}: the click selected nothing"
            unlabelled = _count(await _pixels(page), _is_label)
            assert unlabelled < 10, f"{backend}: {unlabelled} label-coloured pixels before any label"

            await _command(page, "Object names")
            labelled = _count(await _pixels(page), _is_label)
            assert labelled > 30, f"{backend}: the selected box got no label ({labelled} label pixels)"

            # the label is of the selection: with nothing selected there is none
            await _command(page, "Clear selection")
            assert _count(await _pixels(page), _is_label) < 10, f"{backend}: the label outlived the selection"
            await _click(page, *CENTRE)
            again = _count(await _pixels(page), _is_label)
            assert again > 30, f"{backend}: selecting again brought no label back ({again} label pixels)"

            await _command(page, "Object names")
            left = _count(await _pixels(page), _is_label)
            assert left < 10, f"{backend}: switching the labels off left {left} label pixels"
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_take_screenshot_saves_the_view_of_whichever_viewport_is_on_screen(local_viewer, backend):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            async with page.expect_download(timeout=20000) as download:
                await _command(page, "Take screenshot")
            saved = await (await download.value).path()
            picture = Image.open(saved).convert("RGB")
            assert picture.size == (1920, 1080)
            assert _count(picture, _is_model) > 20000, f"{backend}: the screenshot does not show the model"
        finally:
            await browser.close()


def _second_model_glb(tmp_path) -> bytes:
    """A GLB that adds another model beside the one on screen."""
    part = ada.Part("annex")
    part.add_shape(ada.PrimBox("tower", (1.5, 2.5, 0.0), (2.5, 3.5, 2.0)))
    glb = tmp_path / "annex.glb"
    (ada.Assembly("b") / part).to_gltf(glb)
    return glb.read_bytes()


async def _start_viewer_at(playwright, url: str, backend: str, init_script: str | None = None):
    """A page that starts at `url` on `backend`, with nothing opened in it first; skips when WebGPU has
    no adapter here."""
    browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
    page = await browser.new_page(viewport=VIEWPORT)
    await watch_page(page)
    await page.add_init_script(BASE_LOOK)
    if init_script:
        await page.add_init_script(init_script)
    await page.goto(f"{url}&renderer={backend}", timeout=30000)
    if backend != "three" and not await page.evaluate(HAS_ADAPTER):
        await browser.close()
        pytest.skip("this Chromium offers no WebGPU adapter")
    return browser, page


def _store_model(local_viewer, tmp_path, key: str) -> None:
    glb = tmp_path / key
    _model().to_gltf(glb)
    local_viewer.put(key, glb.read_bytes())


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_file_link_opens_on_a_viewer_that_just_started(local_viewer, backend, tmp_path):
    await asyncio.to_thread(_store_model, local_viewer, tmp_path, "linked.glb")
    async with async_playwright() as playwright:
        browser, page = await _start_viewer_at(playwright, local_viewer.url("linked.glb"), backend)
        try:
            # On the viewport's background first: the blank page before the viewer starts is as light as a model.
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn", 40)
            await _until_framed_and_steady(page)
            await _assert_backend(page, backend, NATIVE_STATE[backend])
        finally:
            await browser.close()


async def _link_notice(page: Page, file: str) -> str:
    """What the page says about a link that did not open `file`: in its notice, and nowhere else in the
    stack of toasts the notice is in."""
    notice = page.get_by_test_id("notice-toast")
    await _until(page, notice.is_visible, f"the notice about {file}", 40)
    said = await notice.locator("span").inner_text()
    assert await page.get_by_label(f"Dismiss error for {file}").count() == 0, "the activity toast lists it as well"
    about = notice.locator("xpath=../../*").filter(has_text=file)
    assert await about.count() == 1, f"more than one toast about {file}: {await about.all_inner_texts()}"
    return said


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_file_link_that_cannot_be_opened_says_so(local_viewer, backend):
    async with async_playwright() as playwright:
        browser, page = await _start_viewer_at(playwright, local_viewer.url("missing.glb"), backend)
        try:
            said = await _link_notice(page, "missing.glb")
            assert said.startswith("missing.glb is no longer in storage"), said
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_file_the_viewport_cannot_read_is_an_error_and_not_listed_as_loaded(local_viewer, backend):
    local_viewer.put("broken.glb", b"glTF, but nothing after that")
    async with async_playwright() as playwright:
        browser, page = await _start_viewer_at(playwright, local_viewer.url("broken.glb"), backend)
        try:
            said = await _link_notice(page, "broken.glb")
            opening = "broken.glb could not be opened: "
            assert said.startswith(opening) and said.removeprefix(opening).strip(" ."), said
            answer = await asyncio.to_thread(wait_for_tab, local_viewer, [])
            assert answer["state"]["loaded_models"] == []
            if backend == NATIVE:
                assert said == f"{opening}The renderer could not read this file."
            await _assert_backend(page, backend, NATIVE_STATE[backend])  # the viewport itself is fine
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_the_last_scene_is_restored_on_a_viewer_that_just_started(local_viewer, backend, tmp_path):
    await asyncio.to_thread(_store_model, local_viewer, tmp_path, "last.glb")
    # What a page that had loaded this file from the storage browser leaves behind for the next one.
    record = """localStorage.setItem('ada.sceneRestore:user:me',
        JSON.stringify({v: 1, models: [{kind: 'file', name: 'last.glb'}], camera: null}));"""
    async with async_playwright() as playwright:
        browser, page = await _start_viewer_at(playwright, local_viewer.url(), backend, record)
        try:
            # On the viewport's background first: the blank page before the viewer starts is as light as a model.
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn", 40)
            await _until_framed_and_steady(page)
            await _assert_backend(page, backend, NATIVE_STATE[backend])
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_second_model_joins_the_first_on_whichever_viewport_is_on_screen(local_viewer, backend, tmp_path):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            await _command(page, "Selection tree")
            roots = page.locator("[role=treeitem][aria-level='1']")

            async def one_root():
                return await roots.count() == 1

            await _until(page, one_root, "the Scene tree to list the first model")
            first = _count(await _pixels(page), _is_model)

            await add_model(local_viewer, "annex.glb", _second_model_glb(tmp_path))

            async def two_roots():
                return await roots.count() == 2

            await _until(page, two_roots, f"{backend}: the second model's root in the Scene tree")
            await _command(page, "Fit all")
            await page.wait_for_timeout(1500)
            both = _count(await _pixels(page), _is_model)
            assert (
                both > 20000
            ), f"{backend}: the models are not on screen together ({both} model pixels, {first} before)"

            # the second model's root row selects what that model draws, by its own model's key
            await roots.nth(1).click()
            await page.wait_for_timeout(1000)
            assert (
                _count(await _pixels(page), _is_selected) > 1500
            ), f"{backend}: the second model's row selected nothing"
        finally:
            await browser.close()


# Keeps the WebGPU devices the page makes, so a test can lose them.
KEEP_DEVICES = """window.__devices = [];
if (window.GPUAdapter) {
    const requestDevice = GPUAdapter.prototype.requestDevice;
    GPUAdapter.prototype.requestDevice = async function (...args) {
        const device = await requestDevice.apply(this, args);
        window.__devices.push(device);
        return device;
    };
}"""


async def test_a_lost_device_brings_every_model_back_on_the_three_viewport(local_viewer, tmp_path):
    names = ["first.glb", "second.glb", "third.glb"]
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, NATIVE, init_script=KEEP_DEVICES)
        try:
            for i, name in enumerate(names):
                part = ada.Part(f"part{i}")
                part.add_shape(ada.PrimBox(f"box{i}", (3 * i, 0, 0), (3 * i + 2, 2, 2)))
                (ada.Assembly(f"a{i}") / part).to_gltf(tmp_path / name)
                await add_model(local_viewer, name, (tmp_path / name).read_bytes())
            await _command(page, "Selection tree")
            roots = page.locator("[role=treeitem][aria-level='1']")

            async def all_listed():
                return await roots.count() == len(names)

            await _until(page, all_listed, "the Scene tree to list every model")
            before = await roots.all_inner_texts()

            await page.evaluate("window.__devices.forEach((device) => device.destroy())")

            async def three_took_over():
                state = await page.evaluate("document.documentElement.dataset.nativeViewport")
                return state == "failed" and await all_listed() and await _model_on_screen(page)

            await _until(page, three_took_over, "every model on the three.js viewport", 40)
            await _steady(page, MIDDLE)
            assert await roots.all_inner_texts() == before, "the models came back in another order"
            answer = await asyncio.to_thread(wait_for_tab, local_viewer, [])
            assert answer["state"]["loaded_models"] == names
        finally:
            await browser.close()


def _row_of_boxes() -> ada.Assembly:
    """Three unit boxes in a row along x, a box's width apart: the middle one is at the model's centre."""
    p = ada.Part("row")
    for i, name in enumerate(("left", "middle", "right")):
        p.add_shape(ada.PrimBox(name, (2 * i, 0, 0), (2 * i + 1, 1, 1)))
    return ada.Assembly("a") / p


def _is_box_edge(px) -> bool:  # a selection box's default light blue: lighter than the selection's blue
    return 30 < px[0] < 110 and 140 < px[1] < 205 and px[2] > 220


def _is_x_handle(px) -> bool:  # the red of a selection box's two x handles (the move arrows are a purer red)
    return 190 < px[0] < 250 and 50 < px[1] < 110 and 55 < px[2] < 115


def _box_edges(image: Image.Image) -> int:
    """Box-coloured pixels over the model: the toolbar and the orientation gizmo in the corner, which has
    a blue of its own, are left out."""
    return _count(image.crop((0, 130, 1100, 660)), _is_box_edge)


def _x_handles(image: Image.Image) -> list[tuple[int, int]]:
    """Where the red handles are in the middle of the view, left to right: the centre of each group of
    handle-coloured pixels (a few stray pixels of another colour's edge are no group)."""
    points = sorted((x, y) for y in range(130, 700) for x in range(100, 1100) if _is_x_handle(image.getpixel((x, y))))
    groups: list[list[tuple[int, int]]] = []
    for point in points:
        if groups and point[0] - groups[-1][-1][0] <= 6:
            groups[-1].append(point)
        else:
            groups.append([point])
    return [(sum(x for x, _ in g) // len(g), sum(y for _, y in g) // len(g)) for g in groups if len(g) >= 40]


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_box_selection_on_whichever_viewport_is_on_screen(local_viewer, backend):
    """A selection box, on the three.js viewport and on the three.js-free one: made around the selected
    object from the palette, it is drawn and selects what it holds; dragging a face's handle outwards
    takes in the neighbour; its right-click menu switches it to "fully within", which lets the neighbour
    go again; and a rectangle dragged with Shift selects everything inside it."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await asyncio.to_thread(lambda: _row_of_boxes().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            if backend == NATIVE:
                assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"

            await _click(page, *CENTRE)
            one = _count(await _pixels(page), _is_selected)
            assert one > 3000, f"{backend}: the click selected nothing"

            # a box around the middle object: drawn, and selecting just that object (its neighbours are
            # a box's width away)
            await _command(page, "Box around selection")
            image = await _pixels(page)
            edges = _box_edges(image)
            assert edges > 100, f"{backend}: no selection box is drawn ({edges} box-coloured pixels)"
            boxed = _count(image, _is_selected)
            assert 0.6 * one < boxed < 1.3 * one, f"{backend}: the box selects {boxed} pixels, the object {one}"

            # resize: the outer x handle, dragged away from the other one, reaches a neighbour
            handles = _x_handles(image)
            assert len(handles) >= 2, f"{backend}: the box's x handles are not on screen ({handles})"
            (ax, ay), (bx, by) = handles[0], handles[-1]
            await page.mouse.move(bx, by)
            await page.mouse.down()
            for step in range(1, 9):
                await page.mouse.move(bx + (bx - ax) * 1.3 * step / 8, by + (by - ay) * 1.3 * step / 8)
                await page.wait_for_timeout(40)
            await page.mouse.up()
            await page.wait_for_timeout(800)
            enlarged = _count(await _pixels(page), _is_selected)
            assert enlarged > 1.4 * boxed, f"{backend}: the enlarged box selects {enlarged} pixels, before {boxed}"

            # its menu: only what is fully within, and the neighbour the box merely reaches into goes
            await page.mouse.click(*CENTRE, button="right")
            await page.get_by_role("menuitemradio", name="Fully within").click()
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(700)
            within = _count(await _pixels(page), _is_selected)
            assert within < 0.8 * enlarged, f"{backend}: fully within still selects {within} of {enlarged} pixels"
            assert within > 0.6 * one, f"{backend}: fully within lost the object the box holds ({within} pixels)"

            # without boxes and selection, a window dragged over the whole model selects all three objects
            await _command(page, "Remove selection boxes")
            await _command(page, "Clear selection")
            image = await _pixels(page)
            assert _box_edges(image) < 50, f"{backend}: a removed box is still drawn"
            assert _count(image, _is_selected) < 50, f"{backend}: the selection was not cleared"
            await page.keyboard.down("Shift")
            await page.mouse.move(305, 150)
            await page.mouse.down()
            await page.mouse.move(700, 500, steps=4)
            await page.mouse.move(1200, 790, steps=4)
            await page.mouse.up()
            await page.keyboard.up("Shift")
            await page.wait_for_timeout(800)
            windowed = _count(await _pixels(page), _is_selected)
            assert windowed > 2.2 * one, f"{backend}: the window selected {windowed} pixels, one object is {one}"
        finally:
            await browser.close()


async def _show_result(page: Page, local_viewer, result_file, painted_pixels: int = 5000) -> None:
    """Send an FEA result to the viewer and wait for its first field to be painted."""
    result = ada.from_fem_res(result_file)
    await asyncio.to_thread(lambda: result.show())

    async def coloured():
        return _count(await _pixels(page), _is_coloured) > painted_pixels

    await _until(page, coloured, "the result field to be painted", seconds=40)


async def _select_field(page: Page, name: str) -> None:
    """Pick a result field in the Simulation panel, and wait for the viewer to have taken it."""
    picker = page.locator("select").filter(has=page.locator(f"option[value='{name}']")).first
    before = (await _pixels(page)).tobytes()
    await picker.select_option(name)

    async def painted():
        return await picker.input_value() == name and (await _pixels(page)).tobytes() != before

    await _until(page, painted, f"the field {name} to be painted")
    await page.wait_for_timeout(500)


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_fea_element_fields_and_result_points(local_viewer, backend, fem_files):
    """A field that lives on the elements, not the nodes: each element in its own colour, and a marker
    for each result point of a field that has them, on whichever viewport is on screen."""
    result_file = fem_files / "cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIF"
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_result(page, local_viewer, result_file)
            await _assert_drawing_with(page, backend, state)

            # an element field: painted, and named by the legend
            await _select_field(page, "sesam.element_average.g_stress")
            assert _count(await _pixels(page), _is_coloured) > 5000, f"{backend}: the element field is not painted"
            assert await page.get_by_text("Element average / G-STRESS").count() >= 1, f"{backend}: no legend for it"

            # result points: a marker each, which the panel's switch takes away and brings back
            await _select_field(page, "sesam.resultpoints.g_stress")
            # (counted over the model only: the panel's own switch changes too, and it ends at 527)
            model = (530, 200, 1000, 700)
            with_markers = (await _pixels(page)).crop(model).tobytes()
            markers = page.get_by_label("Result points")
            await markers.uncheck()
            await page.wait_for_timeout(700)
            without_markers = (await _pixels(page)).crop(model).tobytes()
            assert without_markers != with_markers, f"{backend}: switching the result points off changed nothing"
            await markers.check()

            async def markers_back():
                return (await _pixels(page)).crop(model).tobytes() == with_markers

            await _until(page, markers_back, f"{backend}: the result points to be drawn again")
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


def _point_on_result(image: Image.Image) -> tuple[int, int]:
    """A pixel well inside the painted result: the one nearest the middle of its coloured pixels that
    has colour all around it. The panels at the left and the legend at the right are left out."""
    px = image.load()
    step = 4
    coloured = [
        (x, y)
        for y in range(260, image.height - 40, step)
        for x in range(300, 1000, step)
        if all(_is_coloured(px[x + dx, y + dy]) for dx, dy in ((0, 0), (6, 0), (-6, 0), (0, 6), (0, -6)))
    ]
    assert coloured, "no painted result on screen"
    mx = sorted(x for x, _ in coloured)[len(coloured) // 2]
    my = sorted(y for _, y in coloured)[len(coloured) // 2]
    return min(coloured, key=lambda p: (p[0] - mx) ** 2 + (p[1] - my) ** 2)


def _is_ring(px) -> bool:  # the selection's outline, white: nothing else over a painted result is
    return min(px) > 235


def _box_of(image: Image.Image, predicate) -> tuple[int, int, int, int] | None:
    px = image.load()
    found = [(x, y) for y in range(image.height) for x in range(image.width) if predicate(px[x, y])]
    if not found:
        return None
    xs, ys = [x for x, _ in found], [y for _, y in found]
    return min(xs), min(ys), max(xs), max(ys)


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_selected_element_of_a_result_is_outlined_where_it_is_drawn(local_viewer, backend, fem_files):
    """The ring lies right around the selected element, and goes with it when the deformation is scaled up."""
    result_file = fem_files / "cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIF"
    model = (530, 200, 1000, 700)  # clear of the panels and the legend
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_result(page, local_viewer, result_file)
            untouched = await _steady(page, model)
            assert _count(untouched.crop(model), _is_ring) == 0
            x, y = _point_on_result(untouched)

            async def ringed():
                await _click(page, x, y)
                return _count((await _pixels(page)).crop(model), _is_ring) > 40

            async def assert_around():
                image = (await _steady(page, model)).crop(model)
                ring = _box_of(image, _is_ring)
                # (the three.js viewport hardly fills an element of a painted result: only its ring is compared)
                if backend == NATIVE:
                    fill = _box_of(image, _is_selected)
                    assert ring and fill, f"outlined at {ring}, drawn at {fill}"
                    gaps = (fill[0] - ring[0], fill[1] - ring[1], ring[2] - fill[2], ring[3] - fill[3])
                    # two pixels wide, and blended at its rim
                    assert all(1 <= gap <= 5 for gap in gaps), f"outlined at {ring}, drawn at {fill}"
                return ring

            await _until(page, ringed, f"{backend}: the selected element to be outlined")
            undeformed = await assert_around()

            scale = page.get_by_label("Deformation scale").first
            await scale.fill("60")
            await scale.press("Enter")

            async def moved():
                return _box_of((await _pixels(page)).crop(model), _is_ring) not in (None, undeformed)

            await _until(page, moved, f"{backend}: the outline to go with the deformed element", seconds=30)
            await assert_around()
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open question: 'Show all' (core:show-all, utils/scene/visibilityActions.ts showAll) does not bring a "
        "result opened through the local viewer back to the picture before the hide; nothing in it differs by "
        "transport, and the cause is not found yet."
    ),
)
@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_fea_elements_are_picked_listed_and_hidden(local_viewer, backend, fem_files):
    """The elements of a result are objects like any other: the Scene tree lists them, a click on the
    result selects one and its row, and it is hidden and shown again with the viewer's own commands."""
    result_file = fem_files / "cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIF"
    model = (300, 250, 1030, 780)  # the view between the panels and the legend
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_result(page, local_viewer, result_file)
            await _command(page, "Selection tree")
            rows = page.get_by_role("treeitem")

            async def listed():
                return await rows.count() >= 1

            await _until(page, listed, f"{backend}: the Scene tree to list the result")
            # The picture everything below is compared with, once it has stopped changing: on a slow
            # machine the camera is still settling on the result when its tree is listed.
            untouched = await _steady(page, model)

            # 3D -> tree: a click on the result selects the element under it, and its row
            x, y = _point_on_result(untouched)
            selected_row = page.locator("[role=treeitem][aria-selected=true]")

            async def element_selected():
                # (the three.js viewport prepares its picking of a result on the first click, and draws
                # the selection from the second)
                await _click(page, x, y)
                drawn = (await _pixels(page)).crop(model).tobytes() != untouched.crop(model).tobytes()
                return drawn and await selected_row.count() == 1 and (await selected_row.first.inner_text()).strip()

            name = await _until(page, element_selected, f"{backend}: a click on the result to select an element")
            assert name.startswith("E"), f"{backend}: the selected row is {name!r}, not an element"
            picked = (await _pixels(page)).crop(model)
            # the rest of the result keeps its colours under the selection
            assert _count(picked, _is_coloured) > 0.8 * _count(untouched.crop(model), _is_coloured)

            # hidden, the element leaves the picture; shown again, the result is as it was
            await _command(page, "Hide selected")
            hidden = (await _pixels(page)).crop(model).tobytes()
            assert hidden not in (picked.tobytes(), untouched.crop(model).tobytes()), f"{backend}: nothing was hidden"
            await _command(page, "Show all")

            async def restored():
                return (await _pixels(page)).crop(model).tobytes() == untouched.crop(model).tobytes()

            await _until(page, restored, f"{backend}: Show all to bring the element back")
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open regression: the local viewer is served from the single-file bundle, which inlines the "
        "renderer but has no /wasm/, and compact beam solids are expanded in the browser from "
        "/wasm/adacpp_extrude.js (services/feaBeamSolidsCompact.ts WASM_URL); the removed websocket "
        "server expanded them in Python (expand_beam_solid_arrays), so 'Beams as solid' stays disabled. "
        "Not caused by removing the websocket viewer: show() already defaults to this viewer on main, "
        "so the default show() has the gap there too; the removed opt-in only hid it from these tests."
    ),
)
@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_fea_beams_are_drawn_as_their_sections(local_viewer, backend, fem_files):
    """Beam elements as their solid cross-sections: switched on they take the place of the beams'
    lines, carry the field's colours, and each is the element it stands for when clicked."""
    if backend == "three":
        pytest.skip("the three.js viewport's loader does not open a result made of line elements only")
    result_file = fem_files / "cantilever/sesam/static/line/STATIC_LINE_CANTILEVER_SESAMR1.SIF"
    model = (300, 280, 1030, 780)  # the view between the panels and the legend
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_result(page, local_viewer, result_file, painted_pixels=500)
            await _command(page, "Selection tree")
            await _select_field(page, "sesam.element_average.b_stress")
            as_lines = _count((await _pixels(page)).crop(model), _is_coloured)

            sections = page.get_by_label("Beams as solid")
            await sections.check()

            async def drawn_as_sections():
                return _count((await _pixels(page)).crop(model), _is_coloured) > 5 * as_lines

            await _until(page, drawn_as_sections, f"{backend}: the beams to be drawn as their sections")
            await _assert_drawing_with(page, backend, state)

            # a click on a section selects that beam element, in 3D and in the Scene tree
            unselected = _count((await _pixels(page)).crop(model), _is_selected)
            await _click(page, *_point_on_result(await _pixels(page)))
            assert (
                _count((await _pixels(page)).crop(model), _is_selected) > unselected + 300
            ), f"{backend}: no beam selected"
            selected_row = page.locator("[role=treeitem][aria-selected=true]")

            async def row_selected():
                return await selected_row.count() == 1 and (await selected_row.first.inner_text()).strip().startswith(
                    "E"
                )

            await _until(page, row_selected, f"{backend}: the beam's row to be selected in the tree")

            # switched off, the beams are lines again
            await sections.uncheck()

            async def drawn_as_lines():
                return _count((await _pixels(page)).crop(model), _is_coloured) < 2 * as_lines

            await _until(page, drawn_as_lines, f"{backend}: the beams to be drawn as lines again")

            # a beam that only its line draws is still that element: the selection shows on the line,
            # and it is hidden and shown again with the viewer's own commands
            async def line_selected():
                return _count((await _pixels(page)).crop(model), _is_selected) > 20

            await _until(page, line_selected, f"{backend}: the selected beam's line to be drawn as selected")
            with_line = _count((await _pixels(page)).crop(model), _is_coloured)
            # (the palette's key is not taken while the switch has the focus)
            await page.evaluate("document.activeElement.blur()")
            await _command(page, "Hide selected")

            async def line_hidden():
                view = (await _pixels(page)).crop(model)
                return _count(view, _is_selected) == 0 and _count(view, _is_coloured) < with_line - 20

            await _until(page, line_hidden, f"{backend}: the beam's line to be hidden")
            await _command(page, "Show all")

            async def line_back():
                return _count((await _pixels(page)).crop(model), _is_coloured) >= with_line - 20

            await _until(page, line_back, f"{backend}: Show all to bring the beam's line back")

            # and a click on a line selects the beam it draws
            # (hiding the beam left nothing selected)
            assert _count((await _pixels(page)).crop(model), _is_selected) == 0
            # (a line is a few pixels wide: the middle one of its coloured pixels is on it)
            view = (await _pixels(page)).crop(model)
            px = view.load()
            on_line = [(x, y) for y in range(view.height) for x in range(view.width) if _is_coloured(px[x, y])]
            assert on_line, f"{backend}: no coloured line to click"
            x, y = on_line[len(on_line) // 2]
            await _click(page, model[0] + x, model[1] + y)
            await _until(page, line_selected, f"{backend}: a click on a beam's line to select it")
            await _until(page, row_selected, f"{backend}: the clicked beam's row to be selected in the tree")
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_fea_number_labels_follow_whichever_viewport_is_on_screen(local_viewer, backend, fem_files):
    """Element and node numbers over a result: drawn over the model where the viewport on screen puts
    its elements, and placed again when the camera moves."""
    result_file = fem_files / "cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIF"
    async with async_playwright() as playwright:
        # The number labels are part of the desktop UI's view (the classic one has no overlays).
        desktop = "localStorage.setItem('ada:ui', 'desktop')"
        browser, page, state = await _open_viewer(playwright, local_viewer, backend, desktop, empty_pixels=300000)
        try:
            await _show_result(page, local_viewer, result_file)
            await _command(page, "Element numbers")
            labels = page.locator("[data-number-labels] [data-label-kind=element]")

            async def labelled():
                return await labels.count() >= 5

            await _until(page, labelled, f"{backend}: element numbers to be drawn")

            async def places():
                return await labels.evaluate_all(
                    "els => els.map(e => { const r = e.getBoundingClientRect();"
                    " return [e.textContent, Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)]; })"
                )

            # the labels sit on the painted result, not somewhere else in the view (the legend lies over
            # part of the result, and over the labels there)
            before = await places()
            image = await _pixels(page)
            near_result = 0
            for _, x, y in before:
                box = image.crop((x - 14, y - 14, x + 14, y + 14))
                near_result += _count(box, _is_coloured) > 0
            assert near_result >= 0.5 * len(
                before
            ), f"{backend}: {near_result} of {len(before)} labels lie on the result"
            assert all(
                text.isdigit() for text, _, _ in before
            ), f"{backend}: labels {before[:5]} are not element numbers"

            # the camera moves: the labels are placed again
            await page.keyboard.press("Escape")
            await page.mouse.move(*CENTRE)
            await page.mouse.wheel(0, -400)

            async def moved():
                return await labels.count() >= 1 and await places() != before

            await _until(page, moved, f"{backend}: the labels to follow the camera")

            await _command(page, "Node numbers")
            nodes = page.locator("[data-number-labels] [data-label-kind=node]")

            async def nodes_labelled():
                return await nodes.count() >= 5

            await _until(page, nodes_labelled, f"{backend}: node numbers to be drawn")
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()


# A cube cut open by a plane, drawn at one sample a pixel by the renderer the page carries, on a canvas and a
# device of its own: the section caps go on and off, and each frame's middle pixel and GPU errors are kept.
CAPS_AT_ONE_SAMPLE = """async () => {
    const bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const inline = window.ADACPP_RENDER_INLINE;
    if (!inline) throw new Error("the page carries no inlined renderer");
    const device = await (await navigator.gpu.requestAdapter()).requestDevice();
    const errors = [];
    device.addEventListener("uncapturederror", (e) => errors.push(e.error.message));
    const url = URL.createObjectURL(new Blob([bytes(inline.js)], {type: "text/javascript"}));
    const factory = (await import(url)).default;
    const compiled = await WebAssembly.compile(bytes(inline.wasm));
    const instantiateWasm = (imports, receive) => {
        WebAssembly.instantiate(compiled, imports).then((instance) => receive(instance, compiled));
        return {};
    };
    const module = await factory({preinitializedWebGPUDevice: device, instantiateWasm});
    const canvas = document.createElement("canvas");
    canvas.id = "caps-at-one-sample";
    canvas.width = canvas.height = 100;
    document.body.append(canvas);
    const renderer = new module.WebRenderer("#" + canvas.id, navigator.gpu.getPreferredCanvasFormat());
    renderer.resize(100, 100);
    const put = (values, heap) => {
        const at = module._malloc(values.length * 4);
        heap.set(values, at >>> 2);
        return at;
    };
    const floats = (values) => put(values, module.HEAPF32);
    const corners = [-1,-1,-1, 1,-1,-1, 1,1,-1, -1,1,-1, -1,-1,1, 1,-1,1, 1,1,1, -1,1,1];
    const triangles = [0,2,1,0,3,2, 4,5,6,4,6,7, 0,1,5,0,5,4, 3,7,6,3,6,2, 0,4,7,0,7,3, 1,2,6,1,6,5];
    const identity = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1];
    const closed = 2 | 2048 | 65536; // visible, and a solid that is capped where a plane cuts it
    const geometry = renderer.addGeometry(
        0, floats(corners), 8, 0, 0, 0, put(triangles, module.HEAPU32), triangles.length, 0, 0, 0);
    const instance = renderer.addInstance(geometry);
    renderer.setInstance(instance, floats(identity), 0.5, 0.5, 0.5, 1, closed, 0, 0, 1, false, 1, 0, 0);
    const projection = [0.5,0,0,0, 0,0.5,0,0, 0,0,-0.1,0, 0,0,0.5,1];
    renderer.setCamera(floats(identity), floats(projection), true);
    renderer.setBackground(0, 0, 0);
    renderer.setClipPlanes(floats([0, 0, -1, 0]), 1);
    renderer.setSectionCapColor(1, 0, 0, 1);
    renderer.setSampleCount(1);
    const copy = document.createElement("canvas").getContext("2d", {willReadFrequently: true});
    const frames = [];
    for (const caps of [false, true, false, true]) {
        errors.length = 0;
        renderer.setSectionCaps(caps);
        renderer.render();
        copy.clearRect(0, 0, 100, 100);
        copy.drawImage(canvas, 0, 0);
        const pixel = [...copy.getImageData(50, 50, 1, 1).data].slice(0, 3);
        await device.queue.onSubmittedWorkDone();
        await new Promise((resolve) => setTimeout(resolve, 50)); // errors are reported after the frame
        frames.push({caps, pixel, errors: [...errors]});
    }
    canvas.remove();
    device.destroy();
    return frames;
}"""


async def test_section_caps_switch_at_one_sample_a_pixel(local_viewer):
    """The caps need a stencil the scene without them has not. Switched on at one sample a pixel, as while the
    view moves, the renderer has to make its depth target anew, or the GPU refuses every frame."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, NATIVE)
        try:
            frames = await page.evaluate(CAPS_AT_ONE_SAMPLE)
        finally:
            await browser.close()
    assert [f["errors"] for f in frames] == [[]] * 4
    for frame in frames:
        red, green, blue = frame["pixel"]
        assert (red > 150 and green < 80 and blue < 80) == frame["caps"], f"the middle of the cut: {frame}"
