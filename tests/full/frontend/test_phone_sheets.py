"""A phone's bottom sheets (390x844, touch), in both layouts and on both render backends: one is on screen at
a time, the others wait behind it as they were left, and nothing of the 3D view is drawn over the one on
screen. On a computer's screen the same panels stand side by side and the view keeps its overlays.
"""

import asyncio
import contextlib

import pytest
from playwright.async_api import Page, async_playwright

import ada

from ._live import add_model, capture_console
from .test_render_backends import (
    BASE_LOOK,
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    NATIVE,
    VIEWPORT,
    _command,
    _until,
    _until_ready_for_a_scene,
)
from .test_timed_layers import _animated_glb

PHONE = {"width": 390, "height": 844}
LAYOUTS, WAYS = ["classic", "minimal"], ["three", NATIVE]
HANDLE = '[aria-label="Drag to resize the panel"]'
GIZMO = "orientation-gizmo, [data-native-orientation-gizmo]"
# The points of an open sheet (every 8 px) where a press would reach something else, by what it would reach.
COVERED = """(sheet) => {
    const box = sheet.getBoundingClientRect(), over = {};
    for (let y = box.top + 8; y < Math.min(box.bottom, innerHeight); y += 8)
        for (let x = box.left + 8; x < Math.min(box.right, innerWidth) - 4; x += 8) {
            const top = document.elementFromPoint(x, y);
            if (top && !sheet.contains(top)) over[top.outerHTML.slice(0, 80)] = (over[top.outerHTML.slice(0, 80)] ?? 0) + 1;
        }
    return over;
}"""


@contextlib.asynccontextmanager
async def _viewer(local_viewer, layout: str, backend: str, size: dict = PHONE):
    phone = size is PHONE
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            context = await browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
            await context.add_init_script(BASE_LOOK)
            page = await context.new_page()
            console = capture_console(page)
            await page.goto(f"{local_viewer.url()}&preset={layout}&renderer={backend}", timeout=30000)
            if backend == NATIVE and not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            await _until_ready_for_a_scene(page, local_viewer, empty_pixels=50000, console=console)
            yield page
        finally:
            await browser.close()


async def _show_result(page: Page, fem_files) -> None:
    result = ada.from_fem_res(fem_files / "cantilever/calculix/eigen_shell_cantilever_calculix.frd")
    await asyncio.to_thread(lambda: result.show())
    # Mounted, whether or not it is the sheet on screen.
    await page.get_by_title("Play oscillation").wait_for(state="attached", timeout=40000)


def _sheet(page: Page, title: str):
    """The phone sheet of the panel `title`, whether or not it is the one on screen."""
    return page.locator(f"div:has(> {HANDLE})").filter(has=page.get_by_text(title, exact=True))


def _scene(page: Page):
    return _sheet(page, "Scene info")


def _simulation(page: Page):
    return _sheet(page, "Simulation")


async def _toggle(page: Page, layout: str, title: str) -> None:
    """Press the panel's button in the top bar; the Minimal layout has one for neither panel, but a command."""
    if layout == "classic":
        await page.get_by_role("button", name=title, exact=True).tap()
    else:
        await _command(page, title)


async def _tab(sheet, name: str) -> None:
    await sheet.get_by_role("tab", name=name, exact=True).tap()


async def _alone(page: Page, front, away=None) -> None:
    """`front` is on screen with nothing over it, the view's gizmo and the sheet `away` are not on screen."""
    await front.wait_for(state="visible")
    if away is not None:
        await away.wait_for(state="hidden")
        assert await away.count() == 1, "the sheet that is put away is still there"
    await page.locator(GIZMO).wait_for(state="hidden")
    assert await front.evaluate(COVERED) == {}


@pytest.mark.parametrize("backend", WAYS)
@pytest.mark.parametrize("layout", LAYOUTS)
async def test_the_section_controls_are_in_reach_with_a_result_open(local_viewer, fem_files, layout, backend):
    async with _viewer(local_viewer, layout, backend) as page:
        scene, simulation = _scene(page), _simulation(page)
        await _show_result(page, fem_files)
        await _alone(page, simulation)
        await page.get_by_title("Play oscillation").tap()
        playing = page.get_by_title("Pause oscillation")
        await playing.wait_for()

        await _toggle(page, layout, "Scene info")
        await _alone(page, scene, away=simulation)
        await _tab(scene, "View")
        await _tab(scene, "Clip")
        for axis in "XYZ":
            await scene.get_by_role("button", name=f"+ {axis}", exact=True).tap()
        sliders = scene.locator("input[type=range]")
        await _until(page, lambda: _has(sliders, 3), "a slider for each plane")
        slider = sliders.first
        before, box = await slider.input_value(), await slider.bounding_box()
        await page.touchscreen.tap(box["x"] + box["width"] * 0.2, box["y"] + box["height"] / 2)
        assert await slider.input_value() != before, "the slider moves the plane"
        await _alone(page, scene, away=simulation)
        assert await playing.count() == 1, "the result plays on"

        # Left low and scrolled, it comes back so once the sheet opened over it is closed.
        grip = await scene.locator(HANDLE).bounding_box()
        await page.mouse.move(195, grip["y"] + grip["height"] / 2)
        await page.mouse.down()
        await page.mouse.move(195, PHONE["height"] - 280, steps=4)
        await page.mouse.up()
        body = scene.locator("div.overflow-y-auto").last
        await body.evaluate("e => e.scrollTo(0, 60)")
        left = [await body.evaluate("e => e.scrollTop"), await scene.bounding_box()]
        assert left[0] > 0, "the sheet's content scrolls"
        await _toggle(page, layout, "Simulation")
        await _alone(page, simulation, away=scene)
        await _toggle(page, layout, "Simulation")
        await _alone(page, scene)
        assert [await body.evaluate("e => e.scrollTop"), await scene.bounding_box()] == left
        clip = scene.get_by_role("tab", name="Clip", exact=True)
        assert await clip.get_attribute("aria-selected") == "true"

        await _toggle(page, layout, "Scene info")
        await scene.wait_for(state="detached")
        await page.locator(GIZMO).wait_for(state="visible")


async def _has(locator, count: int) -> bool:
    return await locator.count() == count


@pytest.mark.parametrize("layout, backend", [("classic", "three"), ("minimal", NATIVE)])
async def test_a_result_that_arrives_leaves_the_sheet_in_use_and_its_tool(local_viewer, fem_files, layout, backend):
    async with _viewer(local_viewer, layout, backend) as page:
        scene, simulation = _scene(page), _simulation(page)
        await _toggle(page, layout, "Scene info")
        await _tab(scene, "Measure")
        # Found on a sheet that is put away too.
        tool = scene.get_by_role("button", name="Distance", exact=True, include_hidden=True)
        await tool.tap()
        armed = await tool.get_attribute("class")
        await _show_result(page, fem_files)
        await _alone(page, scene, away=simulation)

        if layout == "classic":
            button = page.get_by_role("button", name="Simulation", exact=True)
            assert await button.get_attribute("aria-pressed") == "false"
        await _toggle(page, layout, "Simulation")
        await _alone(page, simulation, away=scene)
        assert await tool.get_attribute("class") == armed, "the tool is still in hand"
        await _toggle(page, layout, "Simulation")
        await _alone(page, scene)


@pytest.mark.parametrize("backend", WAYS)
async def test_the_minimal_layouts_own_sheets_take_turns_with_a_panels(local_viewer, fem_files, backend):
    async with _viewer(local_viewer, "minimal", backend) as page:
        simulation, section = _simulation(page), page.get_by_test_id("minimal-sheet-section")
        button = page.get_by_test_id("minimal-tool-section")
        await _show_result(page, fem_files)
        await button.tap()
        await _alone(page, section, away=simulation)

        await _command(page, "Simulation")
        await _alone(page, simulation, away=section)
        assert await button.get_attribute("aria-pressed") == "false"
        await button.tap()
        await _alone(page, section, away=simulation)
        assert await button.get_attribute("aria-pressed") == "true"

        await section.get_by_role("button", name="Close section").tap()
        await section.wait_for(state="detached")
        await _alone(page, simulation)


@pytest.mark.parametrize("backend", WAYS)
async def test_a_long_storage_panel_takes_turns_with_the_sheets(local_viewer, backend):
    async with _viewer(local_viewer, "minimal", backend) as page:
        for i in range(30):  # a list that reaches the sheets' place
            await asyncio.to_thread(local_viewer.put, f"model_{i:02d}.glb", _animated_glb())
        section, scene = page.get_by_test_id("minimal-sheet-section"), _scene(page)
        storage, files = page.locator('[data-column-slot="core:storage"]'), page.get_by_test_id("minimal-tool-open")
        await page.get_by_test_id("minimal-tool-section").tap()
        await _command(page, "Storage")
        await _alone(page, storage, away=section)
        await page.keyboard.press("Escape")
        assert await section.count() == 1, "Escape does not close a sheet that is not on screen"

        await _command(page, "Scene info")
        await _alone(page, scene, away=storage)
        reached = "document.elementFromPoint(60, 300).closest('[data-testid=minimal-sheets]') === null"
        assert await page.evaluate(reached), "a press where the panel was reaches the view"
        assert await files.get_attribute("aria-pressed") == "false"
        await _command(page, "Scene info")
        await _alone(page, storage, away=section)
        await files.tap()
        await storage.wait_for(state="hidden")
        await _alone(page, section)


@pytest.mark.parametrize("backend", WAYS)
async def test_the_playback_bar_is_not_drawn_over_a_sheet_and_plays_on(local_viewer, backend):
    async with _viewer(local_viewer, "classic", backend) as page:
        await add_model(local_viewer, "moving", _animated_glb())
        bar = page.locator("[data-playback-transport]")
        await bar.wait_for(state="visible", timeout=40000)
        await bar.get_by_role("button", name="Play", exact=True).tap()
        scene = _scene(page)
        await _toggle(page, "classic", "Scene info")
        await scene.wait_for(state="visible")
        covered = await scene.evaluate(COVERED)
        assert not any("data-playback" in over or "absolute bottom-3" in over for over in covered), covered
        await _alone(page, scene)
        await bar.wait_for(state="hidden")
        assert await bar.get_attribute("data-playing") == "true"
        await _toggle(page, "classic", "Scene info")
        await bar.wait_for(state="visible")


@pytest.mark.parametrize("backend", WAYS)
async def test_on_a_computer_the_panels_stand_side_by_side(local_viewer, fem_files, backend):
    async with _viewer(local_viewer, "classic", backend, VIEWPORT) as page:
        await _show_result(page, fem_files)
        scene = page.locator('[data-column-slot="core:scene"]')
        simulation = page.locator('[data-column-slot="core:simulation"]')
        await page.get_by_role("button", name="Scene info", exact=True).click()
        for panel in (scene, simulation):
            await panel.wait_for(state="visible")
            assert await panel.evaluate(COVERED) == {}
        for name in ("Scene info", "Simulation"):
            button = page.get_by_role("button", name=name, exact=True)
            assert await button.get_attribute("aria-pressed") == "true"
        above, below = await scene.bounding_box(), await simulation.bounding_box()
        assert above["y"] + above["height"] <= below["y"]
        gizmo = page.locator(GIZMO)
        assert await gizmo.is_visible()
        box = await gizmo.bounding_box()
        assert box["x"] + box["width"] > VIEWPORT["width"] - 20 and box["y"] + box["height"] > VIEWPORT["height"] - 20
        await page.get_by_role("button", name="Simulation", exact=True).click()
        await simulation.wait_for(state="hidden")
        assert await scene.is_visible()
