"""A 3D mouse moves the camera of whichever viewport is on screen. The device is a pad the browser
lists over the Gamepad API; the page is given one whose cap is held twisted."""

import asyncio
import json
from typing import NamedTuple

import pytest
from PIL import Image, ImageChops
from playwright.async_api import async_playwright

from ._live import ask
from .test_render_backends import (
    NATIVE,
    _model,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _until,
    _until_framed_and_steady,
)


class _View(NamedTuple):
    """The view at one moment: its picture, and where the camera was once that was taken."""

    picture: Image.Image
    camera: str


async def _view(page, local_viewer) -> _View:
    """The middle of the viewport, where the model is: clear of the toolbars and status chips."""
    picture = (await _pixels(page)).crop((340, 150, 940, 650))
    camera = (await asyncio.to_thread(ask, local_viewer, {"action": "get_state"}))["state"]["camera"]
    return _View(picture, f"position {camera['eye']}, target {camera['target']}" if camera else "none")


def _changed(a: _View, b: _View) -> int:
    """How many pixels differ between the two pictures, by however little."""
    bands = ImageChops.difference(a.picture, b.picture).split()
    most = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    return a.picture.width * a.picture.height - most.histogram()[0]


def _told(a: _View, b: _View) -> str:
    """The two views in a failure's words: the pictures alone do not say whether the camera moved."""
    total = a.picture.width * a.picture.height
    return f"{_changed(a, b)} of {total} pixels differ; the camera at the first picture: {a.camera}; at the second: {b.camera}"


# A pad with the vendor's id and six axes, the last (the twist about the vertical) held half way; and
# 3D-mouse support switched on, as the Options panel stores it.
PAD = """
const pad = {
    id: "SpaceMouse Compact (Vendor: 256f Product: c635)", index: 0, connected: true, mapping: "",
    timestamp: 0, axes: [0, 0, 0, 0, 0, 0], buttons: [{pressed: false, value: 0}, {pressed: false, value: 0}],
};
window.__pad = pad;
navigator.getGamepads = () => [pad];
// The device drives a page only while it has focus, which a headless page does not report.
document.hasFocus = () => true;
localStorage.setItem("ada-spacemouse", JSON.stringify(%s));
"""
SETTINGS = {"state": {"enabled": True, "chosen": True}, "version": 0}


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_3d_mouse_turns_the_view_of_whichever_viewport_is_on_screen(local_viewer, backend):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, backend, PAD % json.dumps(SETTINGS))
        try:
            await asyncio.to_thread(lambda: _model().show())
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            await _until_framed_and_steady(page)
            still = await _view(page, local_viewer)
            await page.wait_for_timeout(600)
            now = await _view(page, local_viewer)
            assert _changed(still, now) == 0, f"{backend}: the view moves with the cap at rest: {_told(still, now)}"

            # twist the cap: the view turns, and keeps turning while it is held
            await page.evaluate("window.__pad.axes = [0, 0, 0, 0, 0, 0.5]; window.__pad.timestamp = performance.now()")
            await page.wait_for_timeout(700)
            turned = await _view(page, local_viewer)
            assert _changed(now, turned) > 0, f"{backend}: twisting the cap did not turn the view: {_told(now, turned)}"
            await page.wait_for_timeout(500)
            later = await _view(page, local_viewer)
            assert (
                _changed(turned, later) > 0
            ), f"{backend}: the view stopped while the cap was held: {_told(turned, later)}"

            # release it: the view comes to rest
            await page.evaluate("window.__pad.axes = [0, 0, 0, 0, 0, 0]; window.__pad.timestamp = performance.now()")
            await page.wait_for_timeout(1500)
            rest = await _view(page, local_viewer)
            await page.wait_for_timeout(500)
            end = await _view(page, local_viewer)
            assert (
                _changed(rest, end) == 0
            ), f"{backend}: the view kept moving after the cap was released: {_told(rest, end)}"
        finally:
            await browser.close()
