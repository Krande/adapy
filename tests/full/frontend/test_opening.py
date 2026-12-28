"""Opening the viewer: no part between the page's root and the 3D view waits in a Suspense fallback.

React shows what comes out of a fallback up to 300 ms after the last fallback it showed, so parts nested in
one another that each suspend hold the 3D view back by that much each, however fast they load. Read from
React itself, on the built page: it tells the developer tools' hook of every commit.
"""

import pytest
from playwright.async_api import async_playwright

from ._live import capture_console
from .test_render_backends import (
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    NATIVE,
    VIEWPORT,
    _until_ready_for_a_scene,
)

# Each commit before the one that puts the 3D view in the page: how many boundaries show their fallback.
# What is drawn beside the view (the hosted mode's toasts) may load after it, and holds nothing back.
WATCH = """
(() => {
    const SUSPENSE = 13;
    const seen = (window.__fallbacks = {commits: 0, waiting: 0, view: false});
    window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
        supportsFiber: true, renderers: new Map(), inject: () => 1, checkDCE() {},
        onScheduleFiberRoot() {}, onCommitFiberUnmount() {}, onPostCommitFiberRoot() {},
        onCommitFiberRoot(_id, root) {
            if (seen.view) return;
            seen.commits++;
            seen.view = !!document.querySelector("#canvasParent, [data-native-viewport-host]");
            if (seen.view) return;
            const todo = [root.current];
            while (todo.length) {
                const fiber = todo.pop();
                if (!fiber) continue;
                if (fiber.tag === SUSPENSE && fiber.memoizedState !== null) seen.waiting++;
                todo.push(fiber.sibling, fiber.child);
            }
        },
    };
})();
"""


@pytest.mark.parametrize(
    "query",
    ["", "&preset=minimal", "&ui=desktop", f"&renderer={NATIVE}"],
    ids=["classic", "minimal", "desktop", NATIVE],
)
async def test_nothing_on_the_way_to_the_view_waits_in_a_fallback(local_viewer, query):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        page = await browser.new_page(viewport=VIEWPORT)
        console = capture_console(page)
        await page.add_init_script(WATCH)
        await page.goto(f"{local_viewer.url()}{query}", timeout=30000)
        if NATIVE in query and not await page.evaluate(HAS_ADAPTER):
            await browser.close()
            pytest.skip("this Chromium offers no WebGPU adapter")
        await _until_ready_for_a_scene(page, local_viewer, empty_pixels=200000, console=console)
        seen = await page.evaluate("window.__fallbacks")
        assert await page.locator("[data-minimal-preset]").count() == (1 if "minimal" in query else 0)
        assert seen["view"] and seen["commits"] > 0, seen
        assert seen["waiting"] == 0, seen
        await browser.close()
