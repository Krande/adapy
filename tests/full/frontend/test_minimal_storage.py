"""The Minimal layout has one button for the Storage panel: where the server lists scopes it is the top one,
"Projects and files", on while the panel is on screen and closing it with one press."""

import pytest
from playwright.async_api import Page, async_playwright, expect

from .test_render_backends import CHROMIUM_ARGS, _command

DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}
PANEL = "core:storage"


async def _press_open(page: Page, phone: bool) -> None:
    button = page.get_by_test_id("minimal-tool-open")
    await (button.tap() if phone else button.click())


@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["computer", "phone"])
async def test_the_top_button_opens_and_closes_the_storage_panel(local_viewer, size):
    phone = size is PHONE
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        try:
            context = await browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
            page = await context.new_page()
            await page.goto(f"{local_viewer.url()}&preset=minimal&renderer=three", timeout=30000)
            await page.get_by_test_id("minimal-tabbar" if phone else "minimal-rail").wait_for(timeout=60000)
            top = page.get_by_test_id("minimal-tool-open")
            await expect(top).to_have_accessible_name("Projects and files", timeout=60000)
            await expect(top).to_have_attribute("aria-pressed", "false")

            # One button for the panel, on the rail or the tab bar, and none under More.
            await expect(page.locator(f'[data-panel-toggle="{PANEL}"]')).to_have_count(1)
            if phone:
                await page.get_by_test_id("minimal-tool-more").tap()
                await expect(page.get_by_test_id("minimal-more")).to_be_visible()
            await expect(page.get_by_test_id("minimal-tool-storage")).to_have_count(0)
            if phone:
                await page.get_by_test_id("minimal-tool-more").tap()

            panel = page.get_by_role("heading", name="Storage", exact=True)
            await _press_open(page, phone)
            choice = page.get_by_test_id("minimal-sheet-open").get_by_test_id("minimal-open-storage")
            await (choice.tap() if phone else choice.click())
            await expect(panel).to_be_visible()
            await expect(page.get_by_test_id("minimal-sheet-open")).to_have_count(0)
            await expect(top).to_have_attribute("aria-pressed", "true")

            # The panel leaves its button free: one press closes it, and opens nothing in its place.
            await _press_open(page, phone)
            await expect(panel).to_have_count(0)
            await expect(page.get_by_test_id("minimal-sheet-open")).to_have_count(0)
            await expect(top).to_have_attribute("aria-pressed", "false")

            if not phone:
                # Opened by its command, the button closes it as well.
                await _command(page, "Storage")
                await expect(panel).to_be_visible()
                await expect(top).to_have_attribute("aria-pressed", "true")
                await _press_open(page, phone)
                await expect(panel).to_have_count(0)
        finally:
            await browser.close()
