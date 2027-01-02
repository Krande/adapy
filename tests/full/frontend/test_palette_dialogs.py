"""The command palette's commands that open a dialog, in both layouts of the viewer's own UI, on a wide
window and on a phone's: each draws its dialog, once and on the page; the dialog has the focus, Escape
closes it, also after a click on its text, and the focus goes back to what had it before the palette."""

import asyncio

import pytest
from playwright.async_api import Page, async_playwright

from ._live import add_model, capture_console
from .test_render_backends import (
    BASE_LOOK,
    CHROMIUM_ARGS,
    VIEWPORT,
    _model,
    _until,
    _until_ready_for_a_scene,
)

PHONE = {"width": 390, "height": 844}
# The command, and the name its dialog goes by.
DIALOGS = {
    "About": "About",
    "Keyboard shortcuts": "Keyboard shortcuts",
    "Export model…": "Export",
    "Export selection…": "Export",
    "Report an issue…": "Report an issue",
    "Set colour of selection…": "Set colour",
}
# Something of the page that holds the focus and stays: its first button on screen.
FOCUS_A_BUTTON = """() => {
    const button = [...document.querySelectorAll('button')].find(b => !b.disabled && b.checkVisibility({visibilityProperty: true}));
    button.setAttribute('data-had-focus', '');
    button.focus();
}"""
HAS_FOCUS = "document.activeElement?.hasAttribute('data-had-focus')"


async def _choose(page: Page, label: str, click: bool) -> None:
    """Run the command called exactly `label` from the palette, with Enter or with the pointer."""
    await page.keyboard.press("Control+k")
    palette = page.get_by_role("dialog", name="Command palette")
    await palette.get_by_role("textbox").fill(label)
    row = palette.get_by_role("option").filter(has=page.get_by_text(label, exact=True))
    await row.wait_for()
    assert await row.get_attribute("aria-disabled") != "true", f"{label}: {await row.get_attribute('title')}"
    if click:
        await row.click()
    else:
        assert await row.get_attribute("aria-selected") == "true", f"{label} is the best match"
        await page.keyboard.press("Enter")
    await palette.wait_for(state="detached")


@pytest.mark.parametrize("size", [VIEWPORT, PHONE], ids=["wide", "phone"])
@pytest.mark.parametrize("layout", ["classic", "minimal"])
async def test_each_command_opens_its_dialog_and_gives_the_focus_back(local_viewer, tmp_path, layout, size):
    glb = tmp_path / "boxes.glb"
    await asyncio.to_thread(lambda: _model().to_gltf(glb))
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            page = await browser.new_page(viewport=size)
            console = capture_console(page)
            await page.add_init_script(BASE_LOOK)
            await page.goto(f"{local_viewer.url()}&preset={layout}&renderer=three", timeout=30000)
            await _until_ready_for_a_scene(page, local_viewer, empty_pixels=5000, console=console)
            await add_model(local_viewer, "boxes.glb", glb.read_bytes())

            async def selected() -> bool:
                await _choose(page, "Select all", click=False)
                await page.keyboard.press("Control+k")
                await page.get_by_role("textbox", name="Command").fill("Export selection…")
                row = page.get_by_role("option").filter(has=page.get_by_text("Export selection…", exact=True))
                offered = await row.get_attribute("aria-disabled") != "true"
                await page.keyboard.press("Escape")
                return offered

            await _until(page, selected, "the model to be selected")

            await page.evaluate(FOCUS_A_BUTTON)
            dialogs = page.get_by_role("dialog")
            for label, name in DIALOGS.items():
                await _choose(page, label, click=size is PHONE)
                await page.get_by_role("dialog", name=name, exact=True).wait_for(timeout=5000)
                assert await dialogs.count() == 1, f"{label}: one dialog"
                assert await dialogs.evaluate("d => d.contains(document.activeElement)"), f"{label}: has the focus"
                box = await dialogs.bounding_box()
                assert box["x"] >= 0 and box["y"] >= 0, f"{label}: {box}"
                assert box["x"] + box["width"] <= size["width"], f"{label}: {box}"
                assert box["y"] + box["height"] <= size["height"], f"{label}: {box}"
                # Also after a click on its title, which takes no focus of its own.
                await dialogs.click(position={"x": 20, "y": 20})
                await page.keyboard.press("Escape")
                await dialogs.wait_for(state="detached", timeout=5000)
                assert await page.evaluate(HAS_FOCUS), f"{label}: the focus is back"
        finally:
            await browser.close()
