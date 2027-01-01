"""The three.js viewport's WebGL context: given back when the viewport leaves the page, and kept while the viewport
stays. After a switch and back the scene is drawn by a new renderer, so it is checked too that this one shows the same.
"""

import asyncio

import pytest
from playwright.async_api import Page, async_playwright

from ._live import wait_for_tab
from .test_render_backends import (
    CENTRE,
    HAS_ADAPTER,
    MIDDLE,
    _click,
    _command,
    _count,
    _is_background,
    _is_selected,
    _model,
    _model_on_screen,
    _open_viewer,
    _pixels,
    _steady,
    _until,
)

# Every WebGL context the page makes, and the triangles of the last frame drawn with one (a frame is drawn in one go,
# so it is over when the page's own code is).
WATCH_WEBGL = """
(() => {
    window.__contexts = [];
    window.__triangles = 0;
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
        const context = getContext.call(this, kind, ...rest);
        if (context && String(kind).startsWith("webgl") && !window.__contexts.includes(context)) window.__contexts.push(context);
        return context;
    };
    let frame = null;
    const count = (gl, mode, vertices) => {
        if (mode !== gl.TRIANGLES) return;
        if (frame === null) {
            frame = 0;
            queueMicrotask(() => { window.__triangles = frame; frame = null; });
        }
        frame += vertices / 3;
    };
    const proto = WebGL2RenderingContext.prototype;
    for (const [name, at] of [["drawElements", 1], ["drawArrays", 2]]) {
        const draw = proto[name];
        proto[name] = function (...args) { count(this, args[0], args[at]); return draw.apply(this, args); };
        const several = proto[name + "Instanced"];
        proto[name + "Instanced"] = function (...args) {
            count(this, args[0], args[at] * args[args.length - 1]);
            return several.apply(this, args);
        };
    }
})();
"""
LOST = "window.__contexts.map((c) => c.isContextLost())"
VIEW_STATE = "document.documentElement.dataset.nativeViewport"
# Seconds of drawing handed to the last context at once, in draws whose cost is timed first; then a switch to WebGPU, and
# in ms from there: the longest time the page answered nothing, and when that context was lost. With `back`, three.js is
# chosen again right after instead.
SWITCH_WITH_WORK_QUEUED = """async ([seconds, back]) => {
    const gl = window.__contexts.at(-1);
    const program = gl.createProgram();
    for (const [type, source] of [
        [gl.VERTEX_SHADER, "void main() { gl_Position = vec4(gl_VertexID == 1 ? 3 : -1, gl_VertexID == 2 ? 3 : -1, 0, 1); }"],
        [gl.FRAGMENT_SHADER, `precision highp float; out vec4 colour; void main() {
            float x = gl_FragCoord.x; for (int i = 0; i < 200; i++) x = sin(x + gl_FragCoord.y); colour = vec4(x); }`],
    ]) {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, "#version 300 es\\n" + source);
        gl.compileShader(shader);
        gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
    const was = [gl.getParameter(gl.CURRENT_PROGRAM), gl.getParameter(gl.VERTEX_ARRAY_BINDING), gl.isEnabled(gl.DEPTH_TEST)];
    gl.bindVertexArray(null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.disable(gl.DEPTH_TEST);
    gl.useProgram(program);
    const draw = (n) => { for (let i = 0; i < n; i++) gl.drawArrays(gl.TRIANGLES, 0, 3); };
    const drawn = () => gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4));
    draw(1);
    drawn();
    const before = performance.now();
    draw(5);
    drawn();
    const each = (performance.now() - before) / 5;

    const start = performance.now();
    draw(Math.ceil((seconds * 1000) / each));
    gl.flush(); // with the driver, as the frames of a moment ago are: what is not would be dropped with the context
    gl.useProgram(was[0]); // as three.js has left them
    gl.bindVertexArray(was[1]);
    if (was[2]) gl.enable(gl.DEPTH_TEST);
    await new Promise((done) => setTimeout(done, 500));
    const view = [...document.querySelectorAll("select")].find((s) => [...s.options].some((o) => o.value === "adacpp-native"));
    let silent = 0, last = performance.now();
    const choose = (value) => {
        view.value = value;
        view.dispatchEvent(new Event("change", {bubbles: true}));
    };
    choose("adacpp-native");
    if (back) {
        await new Promise((done) => setTimeout(done, 300));
        return choose("three");
    }
    do {
        await new Promise((done) => setTimeout(done, 5));
        silent = Math.max(silent, performance.now() - last);
        last = performance.now();
    } while (!gl.isContextLost() && last - start < 40000);
    return {silent, gone: gl.isContextLost() ? last - start : null};
}"""
TO_WEBGPU, TO_THREE = "Renderer: adacpp WebGPU", "Renderer: three.js"


async def _switch(page: Page, command: str, state: str) -> None:
    await _command(page, command)

    async def drawn():
        return await page.evaluate(VIEW_STATE) == state and await _model_on_screen(page)

    await _until(page, drawn, f"the model after {command!r}", 40)
    await _steady(page, MIDDLE)


async def _lost(page: Page, contexts: list[bool]) -> None:
    """Which of the page's contexts are lost, in the order they were made: a view that is gone keeps its own until its
    last frames are drawn."""

    async def as_expected():
        return await page.evaluate(LOST) == contexts

    await _until(page, as_expected, f"the contexts lost to be {contexts}")


async def _draws_and_selects(page: Page) -> int:
    """The triangles of a frame of the model; that a click selects in it, with an outline around the selection."""
    assert await _model_on_screen(page)
    triangles = await page.evaluate("window.__triangles")
    assert triangles > 0
    await _click(page, *CENTRE)
    image = await _pixels(page)
    assert _count(image, _is_selected) > 3000, "the click selected nothing"
    outline = _count(image, lambda px: px == (255, 255, 255))
    await _command(page, "Clear selection")
    image = await _pixels(page)
    assert _count(image, _is_selected) < 50
    assert outline - _count(image, lambda px: px == (255, 255, 255)) > 300, "no outline around the selection"
    return triangles


async def _performance_options(page: Page) -> None:
    await _command(page, "Settings")
    await page.get_by_role("tab", name="Performance").click()
    await page.get_by_test_id("measure-views").wait_for(timeout=20000)


async def _shown_model(page: Page, local_viewer) -> None:
    await asyncio.to_thread(wait_for_tab, local_viewer, [])
    await asyncio.to_thread(lambda: _model().show())
    await _until(page, lambda: _model_on_screen(page), "the model to be drawn")
    await _steady(page, MIDDLE)


async def test_switching_to_webgpu_gives_the_webgl_context_back(local_viewer):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            if not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            said: list[str] = []
            page.on("console", lambda m: said.append(m.text) if m.type != "debug" else None)
            page.on("pageerror", lambda e: said.append(str(e)))
            await _shown_model(page, local_viewer)
            triangles = await _draws_and_selects(page)
            assert await page.evaluate(LOST) == [False]

            for switches in (1, 2):
                await _switch(page, TO_WEBGPU, "active")
                await _lost(page, [True] * switches)
                assert "lost" not in (await page.locator("body").inner_text()).lower()
                await _switch(page, TO_THREE, "off")
                await _lost(page, [True] * switches + [False])
                assert await page.evaluate("window.__triangles") == triangles
            # Without waiting for the view: whichever contexts are made, all but the one on screen go.
            for command in (TO_WEBGPU, TO_THREE, TO_WEBGPU, TO_THREE):
                await _command(page, command)
            await _until(page, lambda: _model_on_screen(page), "the model after quick switches", 40)

            async def one_left():
                return (await page.evaluate(LOST)).count(False) == 1

            await _until(page, one_left, "a single context to be left")
            await _steady(page, MIDDLE)
            assert await _draws_and_selects(page) == triangles
            # What three.js and WebGL say of a context that is lost, used when it is, or given another's objects.
            about = [line for line in said if "context" in line.lower()]
            assert not about, about
        finally:
            await browser.close()


async def test_the_page_answers_while_the_last_frames_of_the_old_view_are_drawn(local_viewer):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            if not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            await _shown_model(page, local_viewer)
            await _performance_options(page)
            took = await page.evaluate(SWITCH_WITH_WORK_QUEUED, [6, False])
            assert took["gone"], "the old view's context outlived its last frames"
            assert took["gone"] > 3000, f"the frames were dropped and not drawn, which says nothing: {took}"
            assert took["silent"] < 0.5 * took["gone"], f"the page stood still for the old view's frames: {took}"
        finally:
            await browser.close()


async def test_three_chosen_again_before_its_last_frames_are_drawn_keeps_its_context(local_viewer):
    # A second context would wait for all that is queued in the first, and the page with it.
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            if not await page.evaluate(HAS_ADAPTER):
                pytest.skip("this Chromium offers no WebGPU adapter")
            await _shown_model(page, local_viewer)
            triangles = await _draws_and_selects(page)
            await _performance_options(page)
            await page.evaluate(SWITCH_WITH_WORK_QUEUED, [6, True])
            await page.keyboard.press("Escape")
            await _until(page, lambda: _model_on_screen(page), "the model on the three.js view again", 40)
            await _steady(page, MIDDLE)
            assert await page.evaluate(LOST) == [False]
            assert await page.evaluate("window.__triangles") == triangles
            assert await _draws_and_selects(page) == triangles
        finally:
            await browser.close()


@pytest.mark.parametrize("option", ["Z is up", "Use default orbit controller"])
async def test_a_changed_up_axis_or_controls_keep_the_context(local_viewer, option):
    async with async_playwright() as playwright:
        browser, page, _ = await _open_viewer(playwright, local_viewer, "three", init_script=WATCH_WEBGL)
        try:
            await _shown_model(page, local_viewer)
            triangles = await _draws_and_selects(page)
            for _ in range(2):
                await _command(page, option)
                await _command(page, "Fit all")
                await _until(page, lambda: _model_on_screen(page), f"the model after {option!r}")
                await _steady(page, MIDDLE)
                assert await _draws_and_selects(page) == triangles
                assert _count(await _pixels(page), _is_background) > 200000
            assert await page.evaluate(LOST) == [False]
        finally:
            await browser.close()
