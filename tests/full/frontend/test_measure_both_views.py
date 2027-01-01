"""Options > Performance > "Measure both views": what the open model costs to draw on either renderer. The view
changes by itself for it, so what is checked is that the user's own comes back: their choice of renderer as it is
stored, the model, and the picture down to the pixel -- after a whole run, and after one that was cut short.
"""

import asyncio
import contextlib
import json
import re

import pytest
from PIL import ImageChops
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

import ada

from ._browser_record import watch_page
from ._live import add_model, capture_console
from .test_appearance import _viewport_pixels
from .test_render_backends import (
    BASE_LOOK,
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    KEEP_DEVICES,
    NATIVE,
    NATIVE_STATE,
    STORED,
    _command,
    _count,
    _is_background,
    _is_model,
    _pixels,
    _until,
)

DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 360, "height": 740}
FILE = "measured-model.glb"
RUN_SECONDS = 150
# One batch of each part instead of five: fewer frames to draw in software, the same parts.
ONE_BATCH = "window.__adaViewCostBatches = 1;"
NO_WEBGPU = "Object.defineProperty(Navigator.prototype, 'gpu', {get: () => undefined, configurable: true});"
NO_DEVICE = "if (window.GPUAdapter) GPUAdapter.prototype.requestDevice = () => Promise.reject(new Error('no device'));"
NAMES = {"three": "three.js (WebGL)", NATIVE: "adacpp WebGPU"}
OTHER = {"three": NATIVE, NATIVE: "three"}
PARTS = [
    "As it is",
    "Without edges",
    "Without faces",
    "Without the grid",
    "Background only",
    "Half the pixels each way",
]
VIEW_STATE = "document.documentElement.dataset.nativeViewport"
STORED_SETTINGS = "localStorage.getItem('ada-perf')"
# Whether the measurement's part of the Settings window says a text; the last it said is kept for a failure.
SAYS = """(text) => {
    const part = document.querySelector('[data-testid="measure-views"]');
    if (part) window.__measurementSaid = part.innerText;
    return !!part && part.innerText.includes(text);
}"""


def _glb(tmp_path) -> bytes:
    p = ada.Part("demo")
    p.add_plate(ada.Plate("deck", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.02))
    p.add_shape(ada.PrimBox("box", (1.5, 0.5, 0.02), (2.5, 1.5, 1.0)))
    path = tmp_path / FILE
    (ada.Assembly("a") / p).to_gltf(path)
    return path.read_bytes()


@contextlib.asynccontextmanager
async def _browser_with(local_viewer, tmp_path, backend: str, size: dict = DESKTOP, init_script: str = ""):
    """A browser whose user has chosen `backend`, and the address that opens the model in it."""
    await asyncio.to_thread(local_viewer.put, FILE, _glb(tmp_path))
    phone = size is PHONE
    kept = json.dumps({"state": {"renderBackend": STORED[backend]}, "version": 3})
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            context = await browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
            for script in (BASE_LOOK, ONE_BATCH, init_script):
                await context.add_init_script(script)
            await context.add_init_script(
                f"if (!localStorage.getItem('ada-perf')) localStorage.setItem('ada-perf', {kept!r});"
            )
            yield context
        finally:
            await browser.close()


async def _open(context, local_viewer, backend: str) -> tuple[Page, list[str]]:
    page = await context.new_page()
    console = capture_console(page)
    await watch_page(page)
    await page.goto(local_viewer.url(FILE))
    if backend == NATIVE and not await page.evaluate(HAS_ADAPTER):
        pytest.skip("this Chromium offers no WebGPU adapter")
    await _on_screen(page, backend)
    return page, console


async def _on_screen(page: Page, backend: str) -> None:
    """The model, drawn by `backend`, in a picture that has come to rest."""

    async def drawn():
        if await page.evaluate(VIEW_STATE) != NATIVE_STATE[backend]:
            return False
        image = await _pixels(page)
        # (the blank page before the viewer starts is as light as a model)
        return _count(image, _is_model) > 5000 and _count(image, _is_background) > 20000

    await _until(page, drawn, f"the model on the {backend} view", 60)


async def _performance_options(page: Page):
    """The Settings window at Performance; the measurement's part of it."""
    await _command(page, "Settings")
    await page.get_by_role("tab", name="Performance").click()
    part = page.get_by_test_id("measure-views")
    await part.wait_for(timeout=20000)
    return part


async def _reaches(page: Page, text: str, seconds: float = RUN_SECONDS) -> None:
    """Wait until the measurement says `text`. Looked at in the page, every frame: some stages are over in a
    few tenths of a second, which looks from outside can miss."""
    try:
        await page.wait_for_function(SAYS, arg=text, polling="raf", timeout=seconds * 1000)
    except PlaywrightTimeoutError as exc:
        last = await page.evaluate("window.__measurementSaid")
        raise AssertionError(f"timed out waiting for {text!r} in the measurement, which last said {last!r}") from exc


async def _still_view(page: Page):
    """The view without the Settings window, once two pictures of it are the same."""
    seen = []

    async def same():
        image = (await _viewport_pixels(page)).convert("RGB")
        # The axes in the corner are the page's own drawing, smoothed by the last digits of the pose.
        image.paste((0, 0, 0), (image.width - 130, image.height - 130, image.width, image.height))
        seen.append(image)
        return len(seen) > 1 and seen[-1].tobytes() == seen[-2].tobytes()

    await _until(page, same, "the view to come to rest", 40)
    return seen[-1]


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_both_views_are_measured_and_the_users_own_comes_back(local_viewer, tmp_path, backend):
    async with _browser_with(local_viewer, tmp_path, backend) as context:
        page, console = await _open(context, local_viewer, backend)
        # Turned and with a part hidden: what loading the model again would lose.
        x, y = DESKTOP["width"] // 2, DESKTOP["height"] // 2
        await page.mouse.click(x, y)
        await page.wait_for_timeout(1000)
        await _command(page, "Hide selected")
        await page.mouse.move(x, y)
        await page.mouse.down()
        await page.mouse.move(x + 70, y + 40, steps=6)
        await page.mouse.up()
        await _command(page, "Selection tree")
        part = await _performance_options(page)
        before, stored = await _still_view(page), await page.evaluate(STORED_SETTINGS)

        await part.get_by_role("button", name="Measure both views").click()
        await _reaches(page, f"View 2 of 2: {NAMES[OTHER[backend]]}")
        assert await page.evaluate(STORED_SETTINGS) == stored, "the view shown for a while was stored"
        result = page.get_by_test_id("measure-result")
        await result.wait_for(timeout=RUN_SECONDS * 1000)

        assert await page.evaluate(VIEW_STATE) == NATIVE_STATE[backend]
        assert await page.evaluate(STORED_SETTINGS) == stored
        after = await _still_view(page)
        changed = ImageChops.difference(before, after).getbbox()
        assert changed is None, f"the view is drawn otherwise than before, within {changed}"

        for name in NAMES.values():
            view = result.get_by_role("region", name=name)
            said = await view.inner_text()
            for row in [*PARTS, "As it is, again", "Turning", "Zooming", "Graphics card", "Drawn in software"]:
                assert row in said, f"{name}: no {row!r} in {said}"
        assert "4 samples a pixel" in await result.get_by_role("region", name=NAMES[NATIVE]).inner_text()
        said = await part.inner_text()
        assert f"{NAMES[backend]} was measured first, {NAMES[OTHER[backend]]} second." in said
        for name in (FILE, "measured-model", "127.0.0.1", "deck"):
            assert name not in said
        assert not [line for line in console if line.startswith("[error] [adacpp-native]")]


@pytest.mark.parametrize("backend", ["three", NATIVE])
@pytest.mark.parametrize("how", ["reload", "close", "cancel"])
async def test_a_measurement_cut_short_leaves_the_users_view(local_viewer, tmp_path, backend, how):
    async with _browser_with(local_viewer, tmp_path, backend) as context:
        page, _ = await _open(context, local_viewer, backend)
        part = await _performance_options(page)
        before, stored = await _still_view(page), await page.evaluate(STORED_SETTINGS)
        await part.get_by_role("button", name="Measure both views").click()
        await _reaches(page, f"View 2 of 2: {NAMES[OTHER[backend]]}\nAs it is")
        assert await page.evaluate(VIEW_STATE) == NATIVE_STATE[OTHER[backend]]

        if how == "cancel":
            await part.get_by_role("button", name="Cancel").click()
            await _reaches(page, "Cancelled. Your view is unchanged.", 60)
            assert await page.evaluate(VIEW_STATE) == NATIVE_STATE[backend]
            assert ImageChops.difference(before, await _still_view(page)).getbbox() is None
        elif how == "reload":
            await page.reload()
            await _on_screen(page, backend)
            part = await _performance_options(page)
            await _reaches(page, "The measurement was interrupted. Your view is unchanged.", 20)
            assert await part.get_by_role("button", name="Measure both views again").is_enabled()
        else:
            await page.close()
            page = await context.new_page()
            await page.goto(local_viewer.url())

            async def settled():
                return await page.evaluate(VIEW_STATE) == NATIVE_STATE[backend]

            await _until(page, settled, "the user's own view", 40)
        assert await page.evaluate(STORED_SETTINGS) == stored


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_section_planes_cut_both_views_and_stay(local_viewer, tmp_path, backend):
    """The view shown for a while is cut as the user's is, or the numbers are for two pictures; and afterwards the
    planes are the ones that were set, the one that is off included."""
    async with _browser_with(local_viewer, tmp_path, backend) as context:
        page, _ = await _open(context, local_viewer, backend)
        if not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        await page.keyboard.press("Alt+1")  # from above: a turn about the vertical changes no area
        await page.get_by_role("button", name="Scene info").first.click()
        for tab in ("View", "Clip"):
            await page.get_by_role("tab", name=tab, exact=True).first.click()
        for axis in ("X", "Y"):
            await page.get_by_role("button", name=f"+ {axis}", exact=True).click()
        on = page.get_by_title("Enable / disable")
        await on.nth(1).uncheck()
        # An eighth of the plate is left.
        place = page.get_by_text("X =").locator("xpath=..").locator("input")
        await place.fill("3.5")
        await place.press("Enter")
        await place.blur()  # a field with the focus keeps the keys of the command palette

        async def planes():
            fields = on.first.locator("xpath=../../..").locator("input")
            return await fields.evaluate_all("(all) => all.map((i) => [i.type, i.value, i.checked, i.disabled])")

        def model_pixels(image) -> int:  # beside the panel on the left
            return _count(image.crop((440, 0, *image.size)), _is_model)

        part = await _performance_options(page)
        before, were = await _still_view(page), await planes()
        await on.first.dispatch_event("click")  # (the Settings window may lie over it)
        whole = model_pixels(await _still_view(page))
        await on.first.dispatch_event("click")
        assert await planes() == were
        assert 0 < model_pixels(before) < whole / 3

        await part.get_by_role("button", name="Measure both views").click()
        await _reaches(page, f"View 2 of 2: {NAMES[OTHER[backend]]}\nAs it is")
        # Without faces or with the background alone there is nothing to see: the most of the pictures counts.
        most = 0
        while "View 2 of 2" in (said := await part.inner_text()) and "Turning" not in said and "Zooming" not in said:
            most = max(most, model_pixels(await _viewport_pixels(page)))
        assert 0 < most < whole / 3, f"{most} of {whole} pixels of the model in the other view, which is not cut"
        await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
        assert await part.get_by_role("region").count() == 2, await part.inner_text()

        assert await page.evaluate(VIEW_STATE) == NATIVE_STATE[backend]
        assert await planes() == were
        changed = ImageChops.difference(before, await _still_view(page)).getbbox()
        assert changed is None, f"the view is drawn otherwise than before, within {changed}"


# three.js tells its developer tools of each scene and renderer it makes: how a test gets at the groups.
KEEP_SCENES = """window.__scenes = [];
window.__THREE_DEVTOOLS__ = new EventTarget();
window.__THREE_DEVTOOLS__.addEventListener('observe', (e) => e.detail.isScene && window.__scenes.push(e.detail));"""
# The second model's group, moved in the scene as "Translate" moves it, or back.
MOVE = """(x) => {
    const roots = window.__scenes.flatMap((s) => s.children).filter((o) => o.children[0]?.userData.__sourceSpaceRoot);
    if (roots.length !== 2) throw new Error(`${roots.length} models in the scene`);
    roots[1].position.x = x;
    return roots.map((o) => o.uuid).join();
}"""


async def test_what_the_other_view_would_not_show_keeps_the_one_on_screen(local_viewer, tmp_path):
    """A moved model, one hidden with its eye, "Colour by": each lives in the three.js view alone. The other view would
    draw another picture, and the way back would lose it."""
    async with _browser_with(local_viewer, tmp_path, "three", init_script=KEEP_SCENES) as context:
        page, _ = await _open(context, local_viewer, "three")
        if not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        await add_model(local_viewer, "beside.glb", _glb(tmp_path))
        await _command(page, "Scene info")
        # Listed by the name in the file, which the first model has too.
        await page.get_by_role("button", name="Hide a-2").first.wait_for(timeout=20000)

        part = await _performance_options(page)

        async def only_three(why: str):
            groups = await page.evaluate("window.__scenes.flatMap((s) => s.children).map((o) => o.uuid).join()")
            before = await _still_view(page)
            await part.get_by_role("button", name="Measure both views").click()
            await _reaches(page, "View 1 of")
            await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
            assert f"Only three.js (WebGL) was measured. adacpp WebGPU was not: {why}" in await part.inner_text()
            assert await part.get_by_role("region").count() == 1
            # Beside the panel on the left, whose buttons change colour under the mouse.
            changed = ImageChops.difference(before, await _still_view(page)).crop((440, 0, *before.size))
            assert changed.getbbox() is None
            after = await page.evaluate("window.__scenes.flatMap((s) => s.children).map((o) => o.uuid).join()")
            assert groups == after, "the models were loaded again"

        await page.evaluate(MOVE, 6)
        await only_three("a model was moved")
        await page.evaluate(MOVE, 0)

        await page.get_by_role("button", name="Hide a-2").first.click()
        await only_three("a model is hidden as a whole")
        await page.get_by_role("button", name="Show a-2").first.click()

        await _command(page, "Colour by model")
        await only_three('"Colour by" is on')


async def test_the_outline_of_the_selection_is_in_the_numbers_of_both_views(local_viewer, tmp_path):
    async with _browser_with(local_viewer, tmp_path, "three") as context:

        async def draws(selected: bool) -> dict[str, int]:
            page, _ = await _open(context, local_viewer, "three")
            if not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            if selected:
                await page.mouse.click(DESKTOP["width"] // 2, DESKTOP["height"] // 2)
                await page.wait_for_timeout(1000)
            part = await _performance_options(page)
            await part.get_by_role("button", name="Measure both views").click()
            result = page.get_by_test_id("measure-result")
            await result.wait_for(timeout=RUN_SECONDS * 1000)
            said = {name: await result.get_by_role("region", name=name).inner_text() for name in NAMES.values()}
            await page.close()
            return {name: int(re.search(r"Draws\s+(\d+)", text)[1]) for name, text in said.items()}

        without, selected = await draws(False), await draws(True)
        for name, draws_without in without.items():
            # The mask, the row distances and the ring; three.js also draws the selected faces by themselves.
            assert (
                selected[name] >= draws_without + 3
            ), f"{name}: {draws_without} draws, {selected[name]} with a selection"


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_stored_model_deleted_meanwhile_stays_on_screen(local_viewer, tmp_path, backend):
    """The other view would have to read it from the store again, and so would the way back."""
    async with _browser_with(local_viewer, tmp_path, backend) as context:
        page, _ = await _open(context, local_viewer, backend)
        if not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        part = await _performance_options(page)
        before = await _still_view(page)
        status, _ = await asyncio.to_thread(local_viewer.request, "DELETE", f"api/scopes/user:me/blobs/{FILE}")
        assert status < 300
        await part.get_by_role("button", name="Measure both views").click()
        await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
        said = await part.inner_text()
        assert f"{NAMES[OTHER[backend]]} was not: an open model can't be read again." in said
        assert await part.get_by_role("region").count() == 1
        assert await page.evaluate(VIEW_STATE) == NATIVE_STATE[backend]
        assert ImageChops.difference(before, await _still_view(page)).getbbox() is None


async def test_without_webgpu_the_one_view_is_measured_and_the_reason_said(local_viewer, tmp_path):
    async with _browser_with(local_viewer, tmp_path, "three", init_script=NO_WEBGPU) as context:
        page, _ = await _open(context, local_viewer, "three")
        part = await _performance_options(page)
        await part.get_by_role("button", name="Measure both views").click()
        await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
        said = await part.inner_text()
        assert "adacpp WebGPU was not: this browser has no WebGPU." in said
        assert await part.get_by_role("region").count() == 1
        assert await part.get_by_role("region", name=NAMES["three"]).count() == 1


@pytest.mark.parametrize("how", ["lost while measured", "never started"])
async def test_a_webgpu_view_that_fails_leaves_the_numbers_of_the_other(local_viewer, tmp_path, how):
    lost = how == "lost while measured"
    async with _browser_with(
        local_viewer, tmp_path, "three", init_script=KEEP_DEVICES if lost else NO_DEVICE
    ) as context:
        page, _ = await _open(context, local_viewer, "three")
        if not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        part = await _performance_options(page)
        before, stored = await _still_view(page), await page.evaluate(STORED_SETTINGS)
        await part.get_by_role("button", name="Measure both views").click()
        if lost:

            async def under_way():
                said = await part.inner_text()
                return f"View 2 of 2: {NAMES[NATIVE]}" in said and not any(p in said for p in ("Loading", "As it is"))

            await _until(page, under_way, "a later part of the second view", RUN_SECONDS)
            await page.evaluate("window.__devices.forEach((device) => device.destroy())")
        await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
        said = await part.inner_text()
        why = "its 3D view was lost while measuring" if lost else "it could not start"
        assert f"adacpp WebGPU couldn't be measured: {why}." in said
        assert "Stopped" not in said and "Not every model" not in said
        assert await part.get_by_role("region").count() == 1
        assert "As it is, again" in await part.get_by_role("region", name=NAMES["three"]).inner_text()
        assert await page.evaluate(STORED_SETTINGS) == stored
        assert await page.evaluate("sessionStorage.getItem('ada-view-cost-running')") is None
        assert ImageChops.difference(before, await _still_view(page)).getbbox() is None


async def test_a_renderer_chosen_while_three_is_measured_is_no_lost_view(local_viewer, tmp_path):
    async with _browser_with(local_viewer, tmp_path, "three") as context:
        page, _ = await _open(context, local_viewer, "three")
        if not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        part = await _performance_options(page)
        await part.get_by_role("button", name="Measure both views").click()
        await _reaches(page, f"View 1 of 2: {NAMES['three']}\nWithout")
        # The three.js view leaves the page, and its context with it, under a measurement that listens for its loss.
        await page.get_by_role("combobox").filter(has_text="adacpp WebGPU").first.select_option("adacpp-native")
        await _reaches(page, "Stopped: you chose a renderer.", 60)
        assert "lost" not in await part.inner_text()
        await _on_screen(page, NATIVE)


async def _fits_a_finger(page: Page, part) -> None:
    assert await page.evaluate("document.documentElement.scrollWidth") <= PHONE["width"]
    for button in await part.get_by_role("button").all():
        box = await button.bounding_box()
        name = await button.inner_text()
        assert box["height"] >= 44, f"{name} is {box['height']} px high"
        assert 0 <= box["x"] and box["x"] + box["width"] <= PHONE["width"], f"{name} is off the screen"
    wider = await part.evaluate(
        """(el) => [el, ...el.querySelectorAll('*')].filter((e) => e.scrollWidth > e.clientWidth + 1
        && getComputedStyle(e).display !== 'inline').map((e) => `${e.tagName} ${e.textContent.slice(0, 40)}`)"""
    )
    assert not wider, f"scrolls sideways: {wider}"


async def test_on_a_phone_it_is_started_stopped_and_copied_by_tapping(local_viewer, tmp_path):
    # The clipboard as an insecure page has it: there, and refusing.
    refusing = (
        "Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => Promise.reject(new Error('no'))}});"
    )
    async with _browser_with(local_viewer, tmp_path, "three", PHONE, NO_WEBGPU + refusing) as context:
        page, _ = await _open(context, local_viewer, "three")
        part = await _performance_options(page)
        await _fits_a_finger(page, part)
        await part.get_by_role("button", name="Measure both views").tap()
        await _reaches(page, "As it is")
        await _fits_a_finger(page, part)
        await part.get_by_role("button", name="Cancel").tap()
        await _reaches(page, "Cancelled. Your view is unchanged.", 60)

        await part.get_by_role("button", name="Measure both views").tap()
        await page.get_by_test_id("measure-result").wait_for(timeout=RUN_SECONDS * 1000)
        await _fits_a_finger(page, part)
        await part.get_by_role("button", name="Copy").tap()
        text = part.get_by_label("The result as text")
        await text.wait_for(timeout=5000)
        selected = await text.evaluate("(el) => el.value.slice(el.selectionStart, el.selectionEnd)")
        assert "Turning, ms a frame: median (low-high)" in selected and "three.js (WebGL)" in selected
        await _fits_a_finger(page, part)
