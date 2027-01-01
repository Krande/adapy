"""A feedback item carries the open model and the view, and an admin opens both again from it: on a desktop
window and on a phone's, on each render engine. A recording goes with a question too, and the admin finds it.
The server is the real one (`_feedback_server.py`)."""

import contextlib
import json
import os
import pathlib
import subprocess
import urllib.request

import pytest
from PIL import ImageChops
from playwright.async_api import async_playwright

import ada
from ada.visit import local_runtime as lr

from ._live import ENV_SERVER_PYTHON, capture_console, isolate_home, server_python
from .test_render_backends import (
    BASE_LOOK,
    CHROMIUM_ARGS,
    HAS_ADAPTER,
    NATIVE,
    NATIVE_STATE,
    STORED,
    _command,
    _count,
    _is_background,
    _is_model,
    _pixels,
    _steady,
    _until,
)

DESKTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}
FILE = "plates/panel-a.glb"
ACTION_TIMEOUT_MS = 30000
ORTHOGRAPHIC = "JSON.parse(localStorage.getItem('ada:camera-projection') || '{}').state?.orthographic ?? null"

# A screen to share without the browser's picker: a canvas that keeps changing.
SCREEN = """() => {
    navigator.mediaDevices.getDisplayMedia = async () => {
        const canvas = Object.assign(document.createElement("canvas"), {width: 320, height: 200});
        const ctx = canvas.getContext("2d");
        let n = 0;
        setInterval(() => { ctx.fillStyle = `hsl(${(n += 20)}, 80%, 50%)`; ctx.fillRect(0, 0, 320, 200); }, 50);
        return canvas.captureStream(15);
    };
}"""


class _Server:
    def __init__(self, base: str):
        self.base = base

    def ask(self, path: str, who: str, data: bytes | None = None):
        headers = {"Cookie": f"who={who}", "Content-Type": "application/octet-stream"}
        method = "GET" if data is None else "PUT"
        req = urllib.request.Request(f"{self.base}/api/{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")

    def asset(self, report_id: str, name: str) -> bytes:
        url = f"{self.base}/api/feedback/{report_id}/assets/{name}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Cookie": "who=admin"}), timeout=30) as r:
            return r.read()

    def newest_report(self) -> dict:
        found = self.ask("admin/issue-reports", "admin")
        return self.ask(f"admin/issue-reports/{found['reports'][0]['id']}", "admin")


@pytest.fixture
def server(tmp_path, monkeypatch):
    with running_server("_feedback_server.py", tmp_path, monkeypatch) as running:
        yield running


@contextlib.contextmanager
def running_server(script_name: str, tmp_path, monkeypatch):
    """The viewer server the script beside this file starts, with a home of its own."""
    python = server_python()
    if python is None:
        why = f"no Python with the viewer server's stack: set ${ENV_SERVER_PYTHON}"
        if os.environ.get("CI"):
            pytest.fail(why)
        pytest.skip(why)
    isolate_home(tmp_path, monkeypatch)
    monkeypatch.delenv("ADA_VIEWER_STATIC_PATH", raising=False)
    d = lr._desktop()
    port = d.free_port()
    env = lr.server_environment(port, "unused")
    # Two users, told apart by a cookie, in place of the one user of a local viewer and their token.
    env.pop("ADA_VIEWER_LOCAL_ACCESS_TOKEN")
    log_path = tmp_path / "server.log"
    script = pathlib.Path(__file__).with_name(script_name)
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [python, str(script)], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
        )
    base = f"http://127.0.0.1:{port}"
    try:
        try:
            d.wait_healthy(base + "/", proc, timeout=180, token="", log_hint=f"see {log_path}")
        except d.DesktopError as e:
            pytest.fail(f"{e}\n{log_path.read_text(errors='replace')[-4000:]}")
        yield _Server(base)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def _glb(path: pathlib.Path) -> bytes:
    """Far from the origin, so that the viewer moves it: what a report says is where the model is."""
    p = ada.Part("demo")
    p.add_plate(ada.Plate("deck", [(0, 0), (4, 0), (4, 2), (0, 2)], 0.02, origin=(1000, 2000, 0)))
    p.add_shape(ada.PrimBox("box", (1000.5, 2000.5, 0.02), (1001.5, 2001.5, 1.0)))
    (ada.Assembly("a") / p).to_gltf(path)
    return path.read_bytes()


@contextlib.asynccontextmanager
async def _browser_of(browser, server: _Server, who: str, size: dict, backend: str):
    """A browser of ``who``'s own, with nothing in it but the render engine."""
    phone = size is PHONE
    context = await browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
    context.set_default_timeout(ACTION_TIMEOUT_MS)
    await context.add_cookies([{"name": "who", "value": who, "url": server.base}])
    await context.add_init_script(BASE_LOOK)
    kept = json.dumps({"state": {"renderBackend": STORED[backend]}, "version": 3})
    await context.add_init_script(f"if (!localStorage.getItem('ada-perf')) localStorage.setItem('ada-perf', {kept!r});")
    page = await context.new_page()
    console = capture_console(page)
    try:
        await page.goto(server.base)
        if backend == NATIVE and not await page.evaluate(HAS_ADAPTER):
            pytest.skip("this Chromium offers no WebGPU adapter")
        yield page
        rejected = [line for line in console if line.startswith("[error] [adacpp-native]")]
        assert not rejected, f"the renderer drew a frame that was rejected: {rejected[0]}"
    except BaseException:
        print(f"{who}'s console:\n" + "\n".join(console[-40:]))
        raise
    finally:
        await context.close()


def _middle(size: dict) -> tuple[int, int, int, int]:
    """Where the model is drawn, clear of the toolbar, the axes' gizmo and the messages at the bottom."""
    return (0, 70, size["width"], int(size["height"] * 0.7))


async def _drawn(page, size: dict, backend: str):
    box = _middle(size)

    async def model():
        # (a page that has only started shows neither, whichever engine it will draw with)
        if await page.evaluate("document.documentElement.dataset.nativeViewport") != NATIVE_STATE[backend]:
            return False
        image = (await _pixels(page)).crop(box)
        # Against the viewport's background: the blank page before the viewer has started is as light as a model.
        return _count(image, _is_model) > 5000 and _count(image, _is_background) > 5000

    await _until(page, model, "the model on the screen", 60)
    return (await _steady(page, box)).crop(box)


def _different(a, b) -> float:
    """The share of the picture that differs, by more than an edge's shade."""
    return _count(ImageChops.difference(a, b), lambda px: max(px) > 40) / (a.width * a.height)


async def _fits(page, size: dict) -> None:
    assert await page.evaluate("document.documentElement.scrollWidth") <= size["width"]


async def _send_question(page, size: dict) -> None:
    await page.click("[data-feedback-button]")
    await page.locator("[data-field=category] label", has_text="Question").click()
    await page.fill("[data-field=summary]", "Is the edge of panel-a meant to be open?")
    await page.fill("[data-field=what_happened]", "One side of panel-a.glb has no plate.")
    line = page.locator("[data-feedback-about-line]")
    assert "panel-a.glb" in await line.inner_text()
    await line.click()
    body = page.locator("[data-feedback-about-body]")
    await body.wait_for()
    text = await body.inner_text()
    assert FILE in text and "Shared" in text
    await _fits(page, size)
    await page.get_by_role("button", name="Send", exact=True).click()
    await page.wait_for_selector("[data-feedback-sent]")


def _assert_same_view(a: dict, b: dict) -> None:
    for part in ("position", "target", "up"):
        assert b["camera"][part] == pytest.approx(a["camera"][part], abs=1e-3), part
    assert len(a["planes"]) == len(b["planes"]) == 1
    (p,), (q,) = a["planes"], b["planes"]
    assert q["normal"] == pytest.approx(p["normal"], abs=1e-6)
    assert q["constant"] == pytest.approx(p["constant"], abs=1e-3)
    assert q["enabled"] is p["enabled"] is True


@pytest.mark.parametrize("backend", ["three", NATIVE])
@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])
async def test_an_admin_gets_back_to_the_model_and_view_of_a_feedback_item(server, tmp_path, size, backend):
    server.ask(f"scopes/shared/blobs/{FILE}", "admin", _glb(tmp_path / "m.glb"))
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)

        async with _browser_of(browser, server, "member", size, backend) as page:
            await page.goto(f"{server.base}/?scope=shared&file={FILE}")
            framed = await _drawn(page, size, backend)
            x, y = size["width"] // 2, size["height"] // 2
            await page.mouse.move(x, y)
            await page.mouse.down()
            await page.mouse.move(x + 70, y + 40, steps=6)  # up and round: the model stays in sight
            await page.mouse.up()
            turned = await _drawn(page, size, backend)
            assert _different(framed, turned) > 0.02, "the camera was not turned"
            await _command(page, "Section plane X")
            seen = await _drawn(page, size, backend)
            assert _different(turned, seen) > 0.01, "the plane cuts nothing"
            await _send_question(page, size)

        report = server.newest_report()
        (ref,) = report["model"]["refs"]
        assert (ref["scope"], ref["path"], ref["status"]) == ("shared", FILE, "found")
        view = report["model"]["view"]
        # Where the plate is in its own file, not near the origin where it is drawn.
        assert view["camera"]["target"][:2] == pytest.approx([1002, 2001], abs=3)

        async with _browser_of(browser, server, "admin", size, backend) as page:
            await page.goto(f"{server.base}/admin#reports?id={report['id']}")
            button = page.locator("[data-open-as-reported]")
            await button.wait_for()
            assert await page.locator("[data-model-state]").get_attribute("data-model-state") == "ok"
            await _fits(page, size)
            await button.click()
            told = page.get_by_test_id("reported-view")
            await told.wait_for()
            assert "Opened as reported." in await told.inner_text()
            await told.get_by_role("button", name="Dismiss").click()
            # Dismissed, one line stays with the way back to the admin's own display settings.
            back = told.get_by_role("button", name="Back to my settings")
            assert await told.get_by_role("button").count() == 1 and await back.is_visible()
            box = await told.bounding_box()
            assert box["height"] <= 56 and (await back.bounding_box())["height"] >= (44 if size is PHONE else 24)
            await _fits(page, size)
            again = await _drawn(page, size, backend)
            assert _different(seen, again) < 0.01, "the view is not the reported one"
            await _send_question(page, size)

            await page.get_by_role("dialog").get_by_role("button", name="Close", exact=True).last.click()
            await back.click()
            await told.wait_for(state="detached")
            await _command(page, "Orthographic view")
            assert await page.evaluate(ORTHOGRAPHIC) is True
            await page.reload()
            await page.wait_for_selector("[data-feedback-button]")
            assert await page.evaluate(ORTHOGRAPHIC) is True, "a setting changed after going back was not kept"
        await browser.close()

    _assert_same_view(view, server.newest_report()["model"]["view"])


async def test_a_recording_goes_with_a_question_and_an_admin_opens_it(server):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)

        async with _browser_of(browser, server, "member", DESKTOP, "three") as page:
            await page.evaluate(SCREEN)
            await page.click("[data-feedback-button]")
            await page.locator("[data-field=category] label", has_text="Question").click()
            await page.fill("[data-field=summary]", "How is the grid hidden?")
            await page.fill("[data-field=what_happened]", "The recording shows the grid.")
            await page.get_by_label("Record my screen too").check()
            await page.click("[data-feedback-record]")
            bar = page.locator("[data-feedback-recording-bar]")
            await bar.wait_for()
            assert await page.locator("[data-feedback-form]").count() == 0, "the form covers what is recorded"
            await page.wait_for_timeout(2500)  # the recorder gives a piece a second
            await bar.get_by_role("button", name="Stop").click()
            recorded = page.locator("[data-feedback-recording]")
            await recorded.wait_for()
            assert "+ screen video" in await recorded.inner_text()
            await page.get_by_role("button", name="Send", exact=True).click()
            await page.wait_for_selector("[data-feedback-sent]")
            await page.get_by_role("button", name="Send more").click()
            await page.wait_for_selector("[data-feedback-form]")
            assert await recorded.count() == 0, "the sent recording is still in the draft"

        report = server.newest_report()
        assert report["category"] == "question"
        assert set(report["assets"]) == {"trace.json", "recording.webm"}
        assert json.loads(server.asset(report["id"], "trace.json"))["format"] == "ada.viewer/feedback-trace@1"
        assert server.asset(report["id"], "recording.webm").startswith(b"\x1a\x45\xdf\xa3")

        async with _browser_of(browser, server, "admin", DESKTOP, "three") as page:
            await page.click("[data-feedback-button]")
            await page.click("[data-feedback-tab=log]")
            await page.get_by_role("checkbox").check()  # everyone's
            row = page.locator("[data-feedback-log] li", has_text="How is the grid hidden?")
            assert "Question" in await row.inner_text()
            for name in ("trace.json", "recording.webm"):
                async with page.expect_response(lambda r, n=name: r.url.endswith(f"/assets/{n}")) as got:
                    await row.get_by_role("button", name=name).click()
                assert (await got.value).ok
            assert await row.locator("[data-asset-problem]").count() == 0
        await browser.close()
