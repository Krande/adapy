"""The Minimal layout's card in the middle of an empty view: closed by mouse, touch and keyboard, it gives the
view under it back, a file is still opened from the button beside the view, and a reload brings the card back.
"""

import asyncio
import contextlib

import pytest
from playwright.async_api import Page, async_playwright

from ._live import ask, capture_console
from .test_render_backends import (
    BASE_LOOK,
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    NATIVE,
    VIEWPORT,
    _model,
    _model_on_screen,
    _until,
    _until_ready_for_a_scene,
)

PHONE = {"width": 390, "height": 844}
# Too low for the card: what is in it scrolls.
LOW = {"width": 1280, "height": 300}
CARD, CLOSE, BODY = "minimal-empty", "minimal-empty-close", "minimal-empty-body"
OPEN_TOOL = "minimal-tool-open"
FOCUSED = "document.activeElement?.dataset?.testid ?? null"


@contextlib.asynccontextmanager
async def _empty_view(local_viewer, backend: str = "three", size: dict = VIEWPORT):
    """The Minimal layout with nothing open, on `backend`."""
    phone = size is PHONE
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            context = await browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
            await context.add_init_script(BASE_LOOK)
            page = await context.new_page()
            console = capture_console(page)
            await page.goto(f"{local_viewer.url()}&preset=minimal&renderer={backend}", timeout=30000)
            if backend == NATIVE and not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            await _ready(page, local_viewer, console)
            yield page, console
        finally:
            await browser.close()


async def _ready(page: Page, local_viewer, console) -> None:
    await _until_ready_for_a_scene(page, local_viewer, empty_pixels=50000, console=console)
    await page.get_by_test_id(CARD).wait_for()


async def _camera(local_viewer) -> dict:
    camera = (await asyncio.to_thread(ask, local_viewer, {"action": "get_state"}))["state"]["camera"]
    assert camera, "the view has a camera"
    return camera


async def _until_camera_moved(page: Page, local_viewer, before: dict, how: str) -> None:
    async def moved():
        return await _camera(local_viewer) != before

    await _until(page, moved, f"the camera to move by {how}")


async def _middle(page: Page) -> tuple[float, float]:
    """The middle of the card: where the view has to answer once it is closed."""
    box = await page.get_by_test_id(BODY).bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


async def _size_of_close(page: Page) -> float:
    box = await page.get_by_test_id(CLOSE).bounding_box()
    return min(box["width"], box["height"])


async def _drag(page: Page, x: float, y: float) -> None:
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x + 90, y + 30, steps=6)
    await page.mouse.up()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_closed_with_the_mouse_the_view_answers_where_the_card_was(local_viewer, backend):
    async with _empty_view(local_viewer, backend) as (page, console):
        x, y = await _middle(page)
        assert await _size_of_close(page) >= 32
        await page.get_by_test_id(CLOSE).click()
        await page.get_by_test_id(CARD).wait_for(state="detached")

        start = await _camera(local_viewer)
        await _drag(page, x, y)
        await _until_camera_moved(page, local_viewer, start, "a drag")
        await page.wait_for_timeout(700)  # the drag's own motion runs out
        turned = await _camera(local_viewer)
        await page.mouse.wheel(0, -300)
        await _until_camera_moved(page, local_viewer, turned, "the wheel")

        await page.reload()
        await _ready(page, local_viewer, console)


async def test_the_close_button_stays_in_reach_on_a_low_screen(local_viewer):
    async with _empty_view(local_viewer) as (page, _):
        await page.set_viewport_size(LOW)
        body = page.get_by_test_id(BODY)
        assert await body.evaluate("e => e.scrollHeight > e.clientHeight"), "the card scrolls"
        await body.evaluate("e => e.scrollTo(0, e.scrollHeight)")
        close, scrolled = await page.get_by_test_id(CLOSE).bounding_box(), await body.bounding_box()
        assert close["y"] >= 0
        assert close["y"] + close["height"] <= scrolled["y"], "over none of what scrolls"
        await page.get_by_test_id(CLOSE).click()
        await page.get_by_test_id(CARD).wait_for(state="detached")


async def test_closed_by_touch_on_a_phone_a_finger_turns_the_view_where_the_card_was(local_viewer):
    async with _empty_view(local_viewer, size=PHONE) as (page, _):
        x, y = await _middle(page)
        assert await _size_of_close(page) >= 44
        await page.get_by_test_id(CLOSE).tap()
        await page.get_by_test_id(CARD).wait_for(state="detached")

        start = await _camera(local_viewer)
        cdp = await page.context.new_cdp_session(page)
        for kind, dx in [("touchStart", 0), *(("touchMove", 15 * i) for i in range(1, 7)), ("touchEnd", None)]:
            points = [] if dx is None else [{"x": x + dx, "y": y + dx / 3}]
            await cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
        await _until_camera_moved(page, local_viewer, start, "a finger")


async def test_closed_with_escape_a_file_is_opened_from_the_keyboard(local_viewer, tmp_path):
    glb = tmp_path / "boxes.glb"
    await asyncio.to_thread(lambda: _model().to_gltf(glb))
    async with _empty_view(local_viewer) as (page, _):
        # Playwright catches the file picker only once it was told to, and doesn't wait for that: told only
        # at the key press that opens the picker, it can come too late on a busy machine.
        page.on("filechooser", lambda _: None)
        # A dialog over the card has the key first.
        await page.keyboard.press("?")
        dialog = page.get_by_role("dialog")
        await dialog.wait_for()
        await page.keyboard.press("Escape")
        await dialog.wait_for(state="detached")
        assert await page.get_by_test_id(CARD).count() == 1

        await page.keyboard.press("Escape")
        await page.get_by_test_id(CARD).wait_for(state="detached")
        assert await page.evaluate(FOCUSED) == OPEN_TOOL

        await page.keyboard.press("Enter")
        computer = page.get_by_test_id("minimal-open-computer")
        await computer.focus()
        async with page.expect_file_chooser() as chooser:
            await page.keyboard.press("Enter")
        await (await chooser.value).set_files(glb)
        await _until(page, lambda: _model_on_screen(page), "the model to be drawn", 40)
