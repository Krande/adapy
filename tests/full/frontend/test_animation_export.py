"""The animation export (a GIF here) filmed through a scene camera, on the three.js viewport and on the
three.js-free one, which draws with the adacpp WebGPU renderer alone and makes no WebGL context.

A camera that flies past the model is kept in the page's storage before the viewer starts; the test
opens the Timeline panel, looks through the camera, and exports the camera animation. What is asserted
is the file the page saves: as many frames as the clock's length at the frame rate, the size asked for,
the model in every frame, and a different picture at the end than at the start, because the camera moved.
"""

import asyncio
import io
import json

import pytest
from PIL import Image, ImageSequence
from playwright.async_api import Page, async_playwright

import ada

from .test_render_backends import (
    NATIVE,
    _assert_drawing_with,
    _command,
    _model,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _until,
)

SWEEP_FRAMES = 36  # one cycle of a mode shape (utils/scene/fea/animationExport/framePlan.ts)

# One second of camera animation at 6 frames a second: frames at 0, 1/6, ..., 1 s.
FPS = 6
LENGTH = 1.0
FRAMES = 7
# 360p at 16:9.
SIZE = (640, 360)


def _shot(position, target, fov):
    return {"position": position, "target": target, "fovDeg": fov}


# The model (see test_render_backends._model) is a 4 x 2 plate with a box on it, z up. The camera
# starts in front of it and swings round to its side, looking at its middle.
CAMERA = {
    "id": "cam-e2e",
    "name": "Fly-by",
    "color": "#f472b6",
    "visible": True,
    "shot": _shot([2, -7, 3], [2, 1, 0.5], 50),
    "keys": [
        {"id": "k0", "t": 0, "shot": _shot([2, -7, 3], [2, 1, 0.5], 50), "interp": "linear"},
        {"id": "k1", "t": LENGTH, "shot": _shot([10, 1, 3], [2, 1, 0.5], 35), "interp": "linear"},
    ],
}
SEED = f"""
localStorage.setItem('ada.viewer.sceneCameras@1', {json.dumps(json.dumps({"cameras": [CAMERA], "length": LENGTH}))});
localStorage.setItem('ada.feaAnimationExport.v1', {json.dumps(json.dumps(
    {"format": "gif", "resolution": 360, "aspect": "16:9", "fps": FPS, "legend": False, "gizmo": False}))});
"""


def _background(px) -> bool:  # the viewport's dark grey
    return max(px) < 80 and max(px) - min(px) < 12


def _model_px(px) -> bool:  # the model's light grey
    return min(px) > 150 and max(px) - min(px) < 25


def _camera_colour(px) -> bool:  # the camera's own colour, #f472b6
    return px[0] > 200 and 90 < px[1] < 140 and px[2] > 150


def _frames(gif: bytes) -> list[Image.Image]:
    return [frame.convert("RGB") for frame in ImageSequence.Iterator(Image.open(io.BytesIO(gif)))]


def _share(image: Image.Image, predicate) -> float:
    n = sum(count for count, colour in image.getcolors(maxcolors=image.width * image.height) if predicate(colour))
    return n / (image.width * image.height)


async def _export(page: Page) -> bytes:
    """Open the Timeline panel, look through the camera, and export: the bytes of the file saved."""
    await page.mouse.click(40, 760)  # the view has focus, nothing selected
    await page.keyboard.press("Alt+t")
    panel = page.locator("[data-timeline-panel]")
    await panel.wait_for(timeout=20000)
    await panel.locator("[data-camera-look]").first.click()
    await page.wait_for_timeout(1000)
    await panel.locator('button[title="Save the animation as a video or GIF"]').click()
    async with page.expect_download(timeout=180000) as download:
        await page.get_by_role("dialog", name="Export animation").get_by_role("button", name="Export").click()
    path = await (await download.value).path()
    with open(path, "rb") as f:
        return f.read()


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_a_camera_animation_exports_through_the_camera_on_either_viewport(ws_server, backend, tmp_path):
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, ws_server, backend, SEED)
        try:
            await asyncio.to_thread(
                lambda: _model().show(ws_port=ws_server.port, unique_viewer_id=1, liveness_timeout=10)
            )
            await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
            await _assert_drawing_with(page, backend, state)

            gif = await _export(page)
            (tmp_path / f"{backend}.gif").write_bytes(gif)  # kept for a look when it fails
            frames = _frames(gif)
            assert len(frames) == FRAMES, f"{backend}: {len(frames)} frames, expected {FRAMES}"
            assert frames[0].size == SIZE, f"{backend}: frames are {frames[0].size}, expected {SIZE}"
            for i, frame in enumerate(frames):
                assert _share(frame, _model_px) > 0.01, f"{backend}: frame {i} does not show the model"
                assert _share(frame, _background) > 0.2, f"{backend}: frame {i} is not the viewport's picture"
                # The camera looked through is not drawn in its own picture (no frustum round the frame).
                assert _share(frame, _camera_colour) < 0.002, f"{backend}: frame {i} shows the camera itself"
            first, last = frames[0].tobytes(), frames[-1].tobytes()
            changed = sum(a != b for a, b in zip(first, last)) / len(first)
            print(f"{backend}: {len(frames)} frames of {frames[0].size}, {changed:.0%} of the picture changed")
            assert changed > 0.05, f"{backend}: the camera's flight did not change the picture ({changed:.3f})"
            await _assert_drawing_with(page, backend, state)  # still the same viewport after the export
        finally:
            await browser.close()


def _coloured(px) -> bool:  # a result colour map: clearly not grey
    return max(px) - min(px) > 70


@pytest.mark.parametrize("backend", ["three", NATIVE])
async def test_an_fea_result_exports_on_either_viewport(ws_server, backend, fem_files, tmp_path):
    """A mode shape exports one cycle of its deformation sweep from the Simulation panel: painted
    with its colour map in every frame, and moving."""
    result_file = fem_files / "cantilever/calculix/eigen_shell_cantilever_calculix.frd"
    async with async_playwright() as playwright:
        browser, page, state = await _open_viewer(playwright, ws_server, backend, SEED)
        try:
            result = ada.from_fem_res(result_file)
            await asyncio.to_thread(lambda: result.show(port=ws_server.port, unique_id=1, ping_timeout=10))

            async def coloured():
                return _share(await _pixels(page), _coloured) > 0.005

            await _until(page, coloured, "the result field to be painted", seconds=40)
            await _assert_drawing_with(page, backend, state)
            button = page.locator('button[title="Save the animation as a video or GIF"]').first
            if not await button.is_visible():
                await _command(page, "Simulation")
            await button.click()
            async with page.expect_download(timeout=180000) as download:
                await page.get_by_role("dialog", name="Export animation").get_by_role("button", name="Export").click()
            gif = (await (await download.value).path()).read_bytes()
            (tmp_path / f"fea-{backend}.gif").write_bytes(gif)
            frames = _frames(gif)
            assert len(frames) == SWEEP_FRAMES, f"{backend}: {len(frames)} frames, expected one sweep of {SWEEP_FRAMES}"
            assert frames[0].size == SIZE
            for i, frame in enumerate(frames):
                assert _share(frame, _coloured) > 0.005, f"{backend}: frame {i} does not show the painted result"
            distinct = len({f.tobytes() for f in frames})
            print(f"{backend}: FEA export {len(frames)} frames of {frames[0].size}, {distinct} distinct")
            assert distinct > SWEEP_FRAMES // 2, f"{backend}: the deformation did not move ({distinct} distinct frames)"
            await _assert_drawing_with(page, backend, state)
        finally:
            await browser.close()
