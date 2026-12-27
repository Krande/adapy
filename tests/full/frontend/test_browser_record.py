"""The line a failed browser test ends with (_browser_record.py): a lost WebGL context is said, with when,
and so is that none was lost."""

import re

from playwright.async_api import async_playwright

from ._browser_record import note_on, watch_page
from .test_render_backends import CHROMIUM_ARGS

# A canvas outside the document that asks for its context twice, and a way to lose it.
PAGE = """data:text/html,<script>
const canvas = document.createElement("canvas");
canvas.getContext("webgl2");
window.lose = () => new Promise((lost) => {
    canvas.addEventListener("webglcontextlost", lost, {once: true});
    canvas.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext();
});
</script>"""


def _line() -> str:
    """What a check that fails now ends with."""
    failure = AssertionError("a check")
    note_on(failure)
    (line,) = failure.__notes__
    return line


async def test_a_failure_says_that_no_context_was_lost():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        page = await browser.new_page()
        await watch_page(page)
        await page.goto(PAGE)
        await browser.close()
    line = _line()
    assert "no WebGL context was lost (1 watched)" in line
    assert "the page did not crash or close early" in line


async def test_a_failure_says_when_the_context_was_lost_also_after_a_reload_and_a_closed_browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        page = await browser.new_page()
        await watch_page(page)
        await page.goto(PAGE)
        await page.evaluate("window.lose()")
        await page.reload()
        await browser.close()
    line = _line()
    lost = re.findall(r"WebGL context lost \(canvas 300x150 outside the document\) at \d+\.\d s", line)
    assert len(lost) == 1, line
    assert "no WebGL context was lost" not in line
