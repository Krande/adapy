"""Undo and redo, and selection boxes kept across a reload, on whichever viewport is on screen: the
three.js one and the three.js-free one answer the same commands and keys through one history."""

import asyncio
import base64

import pytest
from playwright.async_api import async_playwright

import ada

from .test_render_backends import (
    BASE_LOOK,
    CENTRE,
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    NATIVE,
    NATIVE_STATE,
    VIEWPORT,
    _box_edges,
    _click,
    _command,
    _count,
    _is_model,
    _is_selected,
    _model,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _row_of_boxes,
    _start_viewer_at,
    _store_model,
    _until,
    _until_framed_and_steady,
    _until_ready_for_a_scene,
)


async def _picture(page) -> tuple[int, int]:
    """What the view shows, as two numbers: the pixels of selected objects and of unselected ones."""
    image = (await _pixels(page)).crop((300, 130, 1100, 700))
    return _count(image, _is_selected), _count(image, _is_model)


def _same(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return all(abs(x - y) <= 0.05 * max(x, y) + 30 for x, y in zip(a, b))


async def _edit_row(page, label: str):
    """The palette, open, at the Edit menu's command called exactly `label` (other commands share the
    word): its row, to be clicked or looked at."""
    await page.keyboard.press("Control+k")
    await page.wait_for_timeout(300)
    await page.keyboard.type(label)
    await page.wait_for_timeout(400)
    rows = page.get_by_role("option").filter(has=page.get_by_text(label, exact=True))
    row = rows.filter(has=page.get_by_text("Edit", exact=True))
    listed = await page.get_by_role("option").all_inner_texts()
    assert await row.count() == 1, f"the palette lists {listed} for {label!r}"
    return row


async def _edit_command(page, label: str) -> None:
    """Run the Edit menu's command called exactly `label` from the palette."""
    row = await _edit_row(page, label)
    assert (
        await row.get_attribute("aria-disabled") != "true"
    ), f"{label} is offered disabled: {await row.get_attribute('title')}"
    await row.click()
    await page.wait_for_timeout(700)


async def _show_row_of_boxes(page, local_viewer) -> None:
    await asyncio.to_thread(lambda: _row_of_boxes().show())
    await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
    await _until_framed_and_steady(page)


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_undo_and_redo_restore_each_picture(local_viewer, backend):
    """Select, hide the others, show all, hide the selection: four steps. Undo takes the picture back
    through each of them to the model as loaded, and redo forward again, by key and from the palette."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_row_of_boxes(page, local_viewer)
            if backend == NATIVE:
                assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"

            pictures = [await _picture(page)]

            async def step(act, what: str) -> None:
                await act()
                await page.wait_for_timeout(600)
                pictures.append(await _picture(page))
                assert not _same(pictures[-1], pictures[-2]), f"{backend}: {what} changed nothing ({pictures})"

            await step(lambda: _click(page, *CENTRE), "the click")
            assert pictures[1][0] > 3000, f"{backend}: the click selected nothing"
            await step(lambda: _command(page, "Hide others"), "Hide others")
            assert pictures[2][1] < 0.6 * pictures[1][1], f"{backend}: the other objects are still drawn"
            await step(lambda: _command(page, "Show all"), "Show all")
            await step(lambda: _command(page, "Hide selected"), "Hide selected")
            assert pictures[4][0] < 50, f"{backend}: the hidden object is still highlighted"

            async def expect(index: int, after: str) -> None:
                await page.wait_for_timeout(700)
                got = await _picture(page)
                assert _same(got, pictures[index]), f"{backend}: after {after} the view is {got}, not {pictures[index]}"

            # back to the model as loaded: the key, then the palette's command
            await page.mouse.move(*CENTRE)
            await page.keyboard.press("Control+z")
            await expect(3, "the first undo")
            await page.keyboard.press("Control+z")
            await expect(2, "the second undo")
            await _edit_command(page, "Undo")
            await expect(1, "the third undo")
            await page.keyboard.press("Control+z")
            await expect(0, "the fourth undo")

            # and forward again
            await page.keyboard.press("Control+y")
            await expect(1, "the first redo")
            await _edit_command(page, "Redo")
            await expect(2, "the second redo")
            await page.keyboard.press("Control+Shift+z")
            await expect(3, "the third redo")
            await page.keyboard.press("Control+y")
            await expect(4, "the fourth redo")

            # a new action after an undo: what was undone can no longer be redone
            await page.keyboard.press("Control+z")
            await expect(3, "an undo")
            await _command(page, "Clear selection")
            cleared = await _picture(page)
            assert cleared[0] < 50, f"{backend}: the selection was not cleared"
            await page.keyboard.press("Control+y")
            await page.wait_for_timeout(700)
            assert _same(await _picture(page), cleared), f"{backend}: a redo after a new action changed the view"
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_selection_box_is_one_step_and_survives_a_reload(local_viewer, backend):
    """A box made around the selection is one undo step, with the selection it makes. It is kept in
    the browser: after a reload it is drawn again once the model is back, over the same object, and
    selects it again when asked to."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _show_row_of_boxes(page, local_viewer)
            await _click(page, *CENTRE)
            one = (await _picture(page))[0]
            assert one > 3000, f"{backend}: the click selected nothing"

            await _command(page, "Box around selection")
            edges = _box_edges(await _pixels(page))
            assert edges > 100, f"{backend}: no selection box is drawn ({edges} box-coloured pixels)"

            # the box is one step: undo takes it away and leaves the object selected, redo brings it back
            await page.mouse.move(*CENTRE)
            await page.keyboard.press("Control+z")
            await page.wait_for_timeout(700)
            image = await _pixels(page)
            assert _box_edges(image) < 50, f"{backend}: the undone box is still drawn"
            assert _count(image, _is_selected) > 0.6 * one, f"{backend}: undoing the box lost the selection"
            await page.keyboard.press("Control+y")
            await page.wait_for_timeout(700)
            assert _box_edges(await _pixels(page)) > 100, f"{backend}: redo did not bring the box back"

            # reload: the box comes back with the page, and is over the same object once the model is
            await page.reload()
            await _until(page, lambda: page.evaluate("document.readyState === 'complete'"), "the page to load")
            # The reloaded page registers with the viewer anew, and a model sent before it has (or
            # before its viewport is up) is lost: wait as for a page just opened, not a fixed while.
            await _until_ready_for_a_scene(page, local_viewer)
            await _show_row_of_boxes(page, local_viewer)
            if backend == NATIVE:
                assert await page.evaluate("document.documentElement.dataset.nativeViewport") == "active"
            image = await _pixels(page)
            kept = _box_edges(image)
            assert kept > 100, f"{backend}: the box did not survive the reload ({kept} box-coloured pixels)"
            assert _count(image, _is_selected) < 0.3 * one, f"{backend}: restoring a box selected something by itself"

            await _command(page, "Reselect with selection box")
            again = (await _picture(page))[0]
            assert 0.6 * one < again < 1.3 * one, f"{backend}: the kept box selects {again} pixels, the object {one}"
        finally:
            await browser.close()


@pytest.mark.parametrize("first, second", [("three", NATIVE), (NATIVE, "three")])
async def test_a_kept_selection_box_is_over_the_same_object_on_the_other_viewport(local_viewer, first, second):
    """The two viewports place a model differently (the three.js one recentres it). A box kept by one
    is moved by the difference when the other shows the model, so it holds the same object there."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, first)
        try:
            await _show_row_of_boxes(page, local_viewer)
            await _click(page, *CENTRE)
            assert (await _picture(page))[0] > 3000, f"{first}: the click selected nothing"
            await _command(page, "Box around selection")
            assert _box_edges(await _pixels(page)) > 100, f"{first}: no selection box is drawn"

            # The other viewport in a browser of its own, given what the first one stored (the kept
            # boxes): a page that has drawn with one renderer is not asked to start the other.
            stored = await page.evaluate(
                "JSON.stringify(Object.fromEntries(Object.entries(localStorage)"
                ".filter(([k]) => k.startsWith('ada.bboxSelection:'))))"
            )
            assert stored != "{}", f"{first}: no selection box was kept"
            await browser.close()
            restore = f"for (const [k, v] of Object.entries({stored})) localStorage.setItem(k, v);"
            # (the kept box is drawn before any model and can fill the view, so little of the empty
            # viewport's background is left to wait for)
            browser, page, _ = await _open_viewer(playwright, local_viewer, second, restore, empty_pixels=1000)
            await page.wait_for_timeout(1500)
            await _show_row_of_boxes(page, local_viewer)
            assert (await page.evaluate("document.documentElement.dataset.nativeViewport") == "active") == (
                second == NATIVE
            )
            image = await _pixels(page)
            assert _box_edges(image) > 100, f"{second}: the box kept by {first} is not drawn"

            # what the box holds here is the object in the middle of the view, and only that one
            await _command(page, "Reselect with selection box")
            boxed = (await _picture(page))[0]
            middle = (await _pixels(page)).crop((CENTRE[0] - 40, CENTRE[1] - 40, CENTRE[0] + 40, CENTRE[1] + 40))
            assert (
                _count(middle, _is_selected) > 3200
            ), f"{second}: the box from {first} does not hold the middle object"
            await _command(page, "Remove selection boxes")
            await _click(page, *CENTRE)
            one = (await _picture(page))[0]
            assert one > 3000, f"{second}: the click selected nothing"
            assert (
                0.6 * one < boxed < 1.3 * one
            ), f"{second}: the box from {first} selects {boxed} pixels, the object {one}"
        finally:
            await browser.close()


# Files dropped on the page, as a browser hands them over.
DROP = """([name, base64]) => {
    const files = new DataTransfer();
    files.items.add(new File([Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))], name));
    window.dispatchEvent(new DragEvent("drop", {dataTransfer: files, bubbles: true, cancelable: true}));
}"""


def _glb(model: ada.Assembly, path) -> str:
    model.to_gltf(path)
    return base64.b64encode(path.read_bytes()).decode()


def _is_red(px) -> bool:
    return px[0] > 100 and px[1] < 0.4 * px[0] and px[2] < 0.4 * px[0]


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_the_model_built_into_the_page_is_no_step_to_undo(backend, tmp_path):
    """A static page with its model built in: opening it leaves nothing to undo, and Ctrl+Z leaves the
    model on screen. A model the user adds to it is a step, whose undo takes that one alone."""
    from ada.comms.web.serve import start_serving

    red = ada.Assembly("b") / (ada.Part("red") / ada.PrimBox("red box", (0.2, 0.2, 0.1), (1.2, 1.2, 1.5), color="red"))
    added = _glb(red, tmp_path / "red.glb")
    server, _ = start_serving(web_port=0, non_blocking=True, embed_base64_glb=_glb(_model(), tmp_path / "model.glb"))
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
            try:
                page = await browser.new_page(viewport=VIEWPORT)
                await page.add_init_script(BASE_LOOK)
                await page.goto(f"http://localhost:{server.server_address[1]}/?renderer={backend}", timeout=30000)
                if backend == NATIVE and not await page.evaluate(HAS_ADAPTER):
                    pytest.skip("this Chromium offers no WebGPU adapter")
                await _until_framed_and_steady(page)
                state = await page.evaluate("document.documentElement.dataset.nativeViewport")
                assert state == NATIVE_STATE[backend]

                async def nothing_to_undo(when: str) -> None:
                    row = await _edit_row(page, "Undo")
                    assert await row.get_attribute("aria-disabled") == "true", f"{backend}: {when}, Undo is offered"
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(500)

                async def undo_by_key() -> None:
                    await page.mouse.move(*CENTRE)
                    await page.keyboard.press("Control+z")
                    await page.wait_for_timeout(1500)

                await nothing_to_undo("after opening")
                await undo_by_key()
                assert await _model_on_screen(page), f"{backend}: Ctrl+Z after opening took the page's model away"

                async def red_pixels() -> int:
                    return _count(await _pixels(page), _is_red)

                before = await red_pixels()
                await page.evaluate(DROP, ["red.glb", added])

                async def added_too() -> bool:
                    return await red_pixels() > before + 3000

                await _until(page, added_too, "the added model to be drawn")
                await undo_by_key()
                assert await red_pixels() < before + 300, f"{backend}: the added model is still drawn after its undo"
                assert await _model_on_screen(page), f"{backend}: the undo took the page's model away too"
                await nothing_to_undo("with the added model undone")
            finally:
                await browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_step_whose_model_does_not_load_is_said_and_can_be_tried_again(local_viewer, backend, tmp_path):
    await asyncio.to_thread(_store_model, local_viewer, tmp_path, "linked.glb")
    async with async_playwright() as playwright:
        browser, page = await _start_viewer_at(playwright, local_viewer.url("linked.glb"), backend)
        try:
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn", 40)

            async def gone():
                return not await _model_on_screen(page)

            await page.keyboard.press("Control+z")
            await _until(page, gone, "the model to be taken away again")
            await page.route("**/*linked.glb*", lambda route: route.abort())
            await page.keyboard.press("Control+y")
            notice = page.get_by_test_id("notice-toast")
            await notice.wait_for(timeout=40000)
            assert (
                await notice.locator("span").inner_text() == "Could not redo: load linked.glb. You can try Redo again."
            )
            assert await gone()
            await page.unroute("**/*linked.glb*")
            await page.keyboard.press("Control+y")
            await _until(page, lambda: _model_on_screen(page), "the model to be loaded by the second try", 40)
        finally:
            await browser.close()
