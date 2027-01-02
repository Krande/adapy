"""A file opened from disk and a stored file of its name, on both viewports: the stored file, loaded from the
storage list, takes the other one's place."""

import asyncio

import pytest
from playwright.async_api import async_playwright, expect

import ada

from .test_render_backends import (
    CENTRE,
    NATIVE,
    _command,
    _count,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _store_model,
    _until,
)
from .test_undo_and_boxes import DROP, _glb, _is_red

NAME = "deck.glb"


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_stored_file_takes_the_place_of_a_file_from_disk_of_its_name(local_viewer, backend, tmp_path):
    await asyncio.to_thread(_store_model, local_viewer, tmp_path, NAME)
    red = ada.Assembly("b") / (ada.Part("red") / ada.PrimBox("red box", (0, 0, 0), (2, 2, 2), color="red"))
    from_disk = _glb(red, tmp_path / "red.glb")
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:

            async def red_pixels() -> int:
                return _count(await _pixels(page), _is_red)

            async def red_drawn() -> bool:
                return await red_pixels() > none + 3000

            async def stored_alone() -> bool:
                return await _model_on_screen(page) and await red_pixels() < none + 300

            await _command(page, "Storage")
            row = page.locator(f'[data-rowkey="file:{NAME}"]')
            tick = row.get_by_role("checkbox")
            await expect(tick).not_to_be_checked(timeout=60000)
            await _command(page, "Selection tree")
            none = await red_pixels()  # the orientation gizmo's own

            await page.evaluate(DROP, [NAME, from_disk])
            await page.get_by_role("button", name="Open without storing").click()
            await _until(page, red_drawn, "the file from disk to be drawn", 40)
            await expect(tick).not_to_be_checked()
            models = page.locator("[role=treeitem][aria-level='1']")
            await expect(models).to_have_count(1)

            await tick.click()
            await _until(page, stored_alone, "the stored file to be drawn, and it alone", 40)
            await expect(tick).to_be_checked()
            await expect(models).to_have_count(1)

            await page.mouse.move(*CENTRE)
            await page.keyboard.press("Control+z")

            async def empty() -> bool:
                return not await _model_on_screen(page) and not await red_drawn()

            await _until(page, empty, "the stored file to be taken away again")
            await expect(tick).not_to_be_checked()
            await expect(models).to_have_count(0)
        finally:
            await browser.close()
