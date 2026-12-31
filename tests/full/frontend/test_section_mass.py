"""The mass on each side of a section plane, in the panel below the planes: the same numbers on either
viewport, followed while the plane is moved, and unchanged by a flip but for which side is shown."""

import asyncio
import re

import pytest
from playwright.async_api import Page, async_playwright

import ada

from .test_render_backends import (
    CENTRE,
    NATIVE,
    _command,
    _count,
    _is_model,
    _open_viewer,
    _pixels,
    _until,
)
from .test_section_planes import _open_clip_panel, _open_file

MINIMAL = "localStorage.setItem('ada.preset', 'minimal');"


def _far_from_the_origin() -> tuple[float, float, float]:
    return 1000.0, -500.0, 20.0


def _frame() -> ada.Assembly:
    """Two box columns of 6 m with a plate of 20 mm over them, far enough out to be recentred."""
    x, y, z = _far_from_the_origin()
    p = ada.Part("frame")
    for i in range(2):
        p.add_beam(ada.Beam(f"column_{i}", (x + 4 * i, y, z), (x + 4 * i, y, z + 6), "BG300x300x20x20"))
    p.add_plate(ada.Plate("deck", [(-1, -1), (5, -1), (5, 1), (-1, 1)], 0.02, origin=(x, y, z + 6)))
    return ada.Assembly("a") / p


async def _table(page: Page) -> dict[str, tuple[str, str]]:
    """The panel's rows: what each says of the upper and of the lower side."""
    rows = await page.locator("[data-section-mass] tbody tr").evaluate_all(
        "rows => rows.map(r => [...r.children].map(c => c.innerText.trim()))"
    )
    return {r[0]: (r[1], r[2]) for r in rows if len(r) == 3}


async def _sides(page: Page) -> list[str]:
    return await page.locator("[data-section-mass-side]").all_inner_texts()


async def _states(page: Page) -> list[str]:
    return await page.locator("[data-section-mass-state] td + td").all_inner_texts()


async def _open_section_sheet(page: Page) -> None:
    await page.get_by_role("button", name="Section", exact=True).first.click()
    await page.locator("[data-section-mass]").wait_for()


async def _move_to(page: Page, position: float) -> None:
    field = page.locator('label[title^="Section plane position on Z"] input').last
    await field.fill(str(position))
    await field.press("Enter")


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_mass_on_each_side_follows_the_section_plane(local_viewer, backend):
    model = _frame()
    column = 0.3 * 0.3 - 0.26 * 0.26
    rho = 7850.0
    x, y, z = _far_from_the_origin()
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend, MINIMAL)
        try:
            await asyncio.to_thread(lambda: model.show())
            await _until(page, lambda: page.get_by_role("button", name="Section", exact=True).count(), "the tools")
            await _until(page, lambda: _drawn(page), "the model to be drawn")
            await _open_section_sheet(page)
            panel = page.locator("[data-section-mass]")
            assert await panel.locator("table").count() == 0, f"{backend}: numbers without being asked"
            await panel.get_by_role("checkbox", name="Weight on each side of Z").check()

            # A third of the way up the columns: a third of each below, and the plate above.
            await _move_to(page, z + 2)
            await _until(page, lambda: _at(page, z + 2), f"{backend}: the numbers for the plane typed in")
            table = await _table(page)
            below = 2 * column * 2 * rho / 1000
            above = 2 * column * 4 * rho / 1000 + 6 * 2 * 0.02 * rho / 1000
            assert float(table["Total, t"][0]) == pytest.approx(above, abs=2e-3), f"{backend}: {table}"
            assert float(table["Total, t"][1]) == pytest.approx(below, abs=2e-3), f"{backend}: {table}"
            assert float(table["Weight, kN"][1]) == pytest.approx(below * 9.81, abs=2e-2)
            centre = [float(table[f"COG {a}, m"][1]) for a in "XYZ"]
            assert centre == pytest.approx([x + 2, y, z + 1], abs=2e-3), f"{backend}: {centre}"
            assert "roughly" not in await panel.inner_text(), f"{backend}: a mesh was not read as closed"

            # Slid, a step at a time: the numbers go with it.
            slider = page.get_by_label(re.compile("Section plane .* offset")).last
            await slider.focus()
            before = float((await _table(page))["Total, t"][1])
            for _ in range(20):
                await page.keyboard.press("ArrowRight")
            await _until(page, lambda: _more_below(page, before), f"{backend}: the numbers to follow the slider")
            both = [float(v) for v in (await _table(page))["Total, t"]]
            assert sum(both) == pytest.approx(above + below, abs=2e-3), f"{backend}: {both}"

            # Flipped, the sides stay and only what is shown changes.
            await _settled(page)
            sides, table, shown = await _sides(page), await _table(page), await _states(page)
            assert shown == ["shown", "cut away"], f"{backend}: {shown}"
            await _command(page, "Flip section plane")
            await _until(page, lambda: _shown(page, shown[::-1]), f"{backend}: the flipped plane")
            assert await _sides(page) == sides
            assert await _table(page) == table, f"{backend}: a flip changed the numbers"

            # What is cut can be left out instead: neither side has the columns then.
            await panel.get_by_role("radio", name="Precise").focus()
            await page.keyboard.press("ArrowRight")
            assert await panel.get_by_role("radio", name="Fully within").is_checked(), f"{backend}: an arrow key"
            await _until(page, lambda: _says(page, "not counted: 2 objects"), f"{backend}: the columns to be left out")
            assert float((await _table(page))["Total, t"][1]) == 0

            # Or whole on one side; one tab stop leads from the ways to the side.
            await page.keyboard.press("ArrowRight")
            await page.keyboard.press("Tab")
            assert await panel.get_by_role("radio", name="Above").evaluate("e => e === document.activeElement")
            await page.keyboard.press("ArrowRight")
            await _until(page, lambda: _more_below(page, 2 * column * 6 * rho / 1000 - 0.1), f"{backend}: whole below")
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_both_sides_are_the_overview_whatever_happens_to_the_planes(local_viewer, backend):
    """In the Scene panel: a plane dragged by its handle, flipped, another
    one made active, one removed, and the model closed, with the numbers on all the while."""
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            await _open_clip_panel(page)
            await asyncio.to_thread(lambda: _frame().show())
            await _until(page, page.get_by_role("button", name="+ Z", exact=True).is_enabled, "a plane to be offered")
            for axis in "XZ":
                await page.get_by_role("button", name=f"+ {axis}", exact=True).click()
            panel = page.locator("[data-section-mass]")
            await panel.get_by_role("checkbox", name="Weight on each side of Z").check()
            await panel.locator("table").wait_for()
            for way in ("Fully within", "Partially within", "Precise"):
                await panel.get_by_role("radio", name=way).check()
                await _until(page, lambda: _counted(page, way), f"{backend}: {way}")
                if way == "Fully within":
                    # The one way that writes the overview's own total beside the two sides.
                    overview = _number((await panel.inner_text()).split("Both sides and not counted:")[1], " t")
                    column, plate = (0.3 * 0.3 - 0.26 * 0.26) * 6, 6 * 2 * 0.02
                    assert overview == pytest.approx((2 * column + plate) * 7.85, abs=2e-3), f"{backend}: {overview}"
                await _assert_overview(page, overview, f"{backend}: {way}")

            # By the handle, in the middle of the view: the numbers move while it is still held.
            resting = await _sides(page)
            await page.mouse.move(CENTRE[0], CENTRE[1] - 50)
            await page.mouse.down()
            for step in range(1, 9):
                await page.mouse.move(CENTRE[0], CENTRE[1] - 50 - 5 * step)
                await page.wait_for_timeout(50)

            async def held():
                return await _sides(page) != resting

            await _until(page, held, f"{backend}: the numbers to follow the handle while it is held")
            await _assert_overview(page, overview, f"{backend}: held")
            await page.mouse.up()
            await _settled(page)
            await _assert_overview(page, overview, f"{backend}: let go")

            table, shown = await _table(page), await _states(page)
            await page.get_by_label("Plane menu").last.click()
            await page.get_by_role("button", name="Flip direction").click()
            await _until(page, lambda: _shown(page, shown[::-1]), f"{backend}: the flipped plane")
            assert await _table(page) == table, f"{backend}: a flip changed the numbers"

            await page.get_by_title("Attach drag gizmo").first.click()
            await _until(page, lambda: _says(page, "Over X"), f"{backend}: the other plane made active")
            assert "of X" in await panel.inner_text()
            await _assert_overview(page, overview, f"{backend}: the other plane")

            await page.get_by_label("Plane menu").first.click()
            await page.get_by_role("button", name="Delete", exact=True).click()
            await _until(page, lambda: _says(page, "Above Z"), f"{backend}: the plane that is left")
            await _assert_overview(page, overview, f"{backend}: one plane removed")

            await page.get_by_role("button", name="Remove all", exact=True).click()
            await _until(page, lambda: _says(page, "Load a model to see"), f"{backend}: the model to be gone")
            assert await panel.locator("table").count() == 0, f"{backend}: numbers of a model that is gone"
            assert not errors, f"{backend}: {errors}"
        finally:
            await browser.close()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_model_without_a_mass_says_so(local_viewer, backend, fem_files):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend)
        try:
            await _open_clip_panel(page)
            await _open_file(page, local_viewer, fem_files / "sesam/genie_supports_all_kinds_T1.FEM")
            button = page.get_by_role("button", name="+ X", exact=True)
            await _until(page, button.is_enabled, "a plane to be offered", seconds=40)
            await button.click()
            await page.get_by_role("checkbox", name="Weight on each side of X").check()
            await _until(page, lambda: _says(page, "Nothing in the model has a mass."), f"{backend}: to be told")
        finally:
            await browser.close()


def _number(text: str, before: str) -> float:
    return float(re.search(r"([\d.,]+)" + before, text)[1].replace(",", ""))


async def _assert_overview(page: Page, overview: float, what: str) -> None:
    """Side A + side B + what is not counted = the mass overview, all as the page writes them."""
    both = [float(v) for v in (await _table(page))["Total, t"]]
    text = await page.locator("[data-section-mass]").inner_text()
    left_out = (
        _number(text.split("the plane, not counted: ")[1].split(",")[1], " t")
        if "Cut by the plane, not counted" in text
        else 0.0
    )
    # Each of the numbers is rounded to a kilogram.
    assert sum(both) + left_out == pytest.approx(overview, abs=2.1e-3), f"{what}: {both} + {left_out}"


async def _settled(page: Page) -> None:
    """Wait until the numbers have stopped changing."""
    last = None

    async def same():
        nonlocal last
        before, last = last, await page.locator("[data-section-mass]").inner_text()
        return before == last

    await _until(page, same, "the numbers to come to rest")


async def _drawn(page: Page) -> bool:
    return _count(await _pixels(page), _is_model) > 5000


async def _at(page: Page, position: float) -> bool:
    return any(f"Above Z {position:.3f}" in s for s in await _sides(page))


async def _more_below(page: Page, mass: float) -> bool:
    return float((await _table(page))["Total, t"][1]) > mass + 0.05


async def _shown(page: Page, states: list[str]) -> bool:
    return await _states(page) == states


async def _counted(page: Page, way: str) -> bool:
    """The numbers are of this way: only one leaves the cut objects out, and only one splits them."""
    if way == "Fully within":
        return await _says(page, "Cut by the plane, not counted")
    below = float((await _table(page))["Total, t"][1])
    return not await _says(page, "Cut by the plane, not counted") and (below == 0) == (way == "Partially within")


async def _says(page: Page, text: str) -> bool:
    return text in await page.locator("[data-section-mass]").inner_text()
