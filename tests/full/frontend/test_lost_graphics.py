"""The three.js view when the browser takes its WebGL context away, as it does when its graphics process stops: a
message over the view says so, and goes when the picture is back. A view that gives its context back itself says nothing.
The WebGPU view, when its device is lost: the three.js view takes over, and a notice says why.
"""

import pytest
from playwright.async_api import async_playwright

from .test_render_backends import (
    CENTRE,
    HAS_ADAPTER,
    MIDDLE,
    NATIVE,
    _click,
    _count,
    _is_selected,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _steady,
    _until,
)
from .test_webgl_context_release import (
    TO_THREE,
    TO_WEBGPU,
    VIEW_STATE,
    WATCH_WEBGL,
    _lost,
    _shown_model,
    _switch,
)

MESSAGE = "lost-graphics"
LOSE = """() => {
    window.__lose = window.__contexts.at(-1).getExtension("WEBGL_lose_context");
    window.__lose.loseContext();
}"""
RESTORE = "window.__lose.restoreContext()"
FOCUSED = "document.activeElement === document.body || document.activeElement?.tagName"
# Every time the message was on the page, however briefly.
WATCH_MESSAGE = """() => {
    window.__told = 0;
    new MutationObserver(() => { if (document.querySelector('[data-testid="lost-graphics"]')) window.__told++; })
        .observe(document.body, {childList: true, subtree: true});
}"""
WATCH_DEVICES = """(() => {
    window.__devices = [];
    if (!window.GPUAdapter) return;
    const requestDevice = GPUAdapter.prototype.requestDevice;
    GPUAdapter.prototype.requestDevice = async function (...args) {
        const device = await requestDevice.apply(this, args);
        window.__devices.push(device);
        return device;
    };
})();"""
PHONE = {"width": 390, "height": 844}


async def test_a_lost_context_is_said_until_the_picture_is_back(local_viewer):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            await _shown_model(page, local_viewer)
            await _click(page, *CENTRE)
            await page.mouse.move(5, 795)
            before = (await _steady(page, MIDDLE)).crop(MIDDLE)
            assert _count(before, _is_selected) > 3000, "the click selected nothing"
            assert _count(before, lambda px: px == (255, 255, 255)) > 300, "no outline around the selection"
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            focused = await page.evaluate(FOCUSED)

            message = page.get_by_test_id(MESSAGE)
            await page.evaluate(LOSE)
            await message.wait_for()
            assert await message.get_by_role("button", name="Reload page").count() == 0, "it may be back at once"
            assert await page.evaluate(FOCUSED) == focused, "the message took the focus"
            assert _count(await _pixels(page), _is_selected) < 50, "the view still shows the model"

            await page.evaluate(RESTORE)
            await message.wait_for(state="detached")

            async def as_before():
                return (await _pixels(page)).crop(MIDDLE).tobytes() == before.tobytes()

            # The model, the camera and the selection with its outline.
            await _until(page, as_before, "the same picture as before the loss")
            assert not errors, errors
        finally:
            await browser.close()


@pytest.mark.parametrize("preset", ["classic", "minimal"])
async def test_a_context_that_stays_away_offers_a_reload(local_viewer, preset):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            await page.set_viewport_size(PHONE)
            await page.goto(f"{local_viewer.url()}&renderer=three&preset={preset}")
            await page.wait_for_function("window.__contexts.length > 0")
            await page.evaluate(LOSE)
            message = page.get_by_test_id(MESSAGE)
            again = message.get_by_role("button", name="Reload page")
            await again.wait_for(timeout=20000)
            box = await message.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= PHONE["width"], box
            # Nothing else of the page lies over its buttons: these are real clicks.
            await message.get_by_role("button", name="Dismiss").click()
            await message.wait_for(state="detached")

            await page.evaluate(RESTORE)
            await page.wait_for_timeout(500)
            await page.evaluate(LOSE)
            async with page.expect_navigation():
                await again.click(timeout=20000)
            await page.wait_for_function("window.__contexts?.length > 0 && !window.__contexts.at(-1).isContextLost()")
            assert await message.count() == 0
        finally:
            await browser.close()


async def test_a_switched_view_gives_its_context_back_without_a_word(local_viewer):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            if not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            await _shown_model(page, local_viewer)
            await page.evaluate(WATCH_MESSAGE)
            await _switch(page, TO_WEBGPU, "active")
            await _lost(page, [True])
            await _switch(page, TO_THREE, "off")
            assert await _model_on_screen(page)
            assert await page.evaluate("window.__told") == 0
            # The view that came up follows its own context.
            await page.evaluate(LOSE)
            await page.get_by_test_id(MESSAGE).wait_for()
            assert await page.evaluate("window.__told") > 0
        finally:
            await browser.close()


@pytest.mark.parametrize("how", ["lost", "destroyed"])
async def test_a_lost_graphics_card_is_said_where_the_other_view_takes_over(local_viewer, how):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, NATIVE, init_script=WATCH_DEVICES)
        try:
            await _shown_model(page, local_viewer)
            notice = page.get_by_test_id("notice-toast")
            assert await notice.count() == 0
            if how == "lost":
                # The browser's own way to end its graphics process, as a driver that fails does.
                await (await browser.new_browser_cdp_session()).send("Browser.crashGpuProcess")
            else:
                await page.evaluate("window.__devices.forEach((device) => device.destroy())")

            async def taken_over():
                return await page.evaluate(VIEW_STATE) == "failed" and await _model_on_screen(page)

            await _until(page, taken_over, "the model in the three.js view", 40)
            if how == "destroyed":
                assert await notice.count() == 0
                return
            said = await notice.locator("span").inner_text()
            assert said == (
                "The graphics card stopped responding. The model is now shown with three.js (WebGL). "
                "Reload the page to use adacpp WebGPU again."
            )
            assert await page.get_by_test_id(MESSAGE).count() == 0, "the view that took over is not lost as well"
        finally:
            await browser.close()
