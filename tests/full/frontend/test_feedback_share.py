"""A user shares the models of a feedback report, one stored in their personal files and one from their disk; an
admin, who can read neither, opens both with one press in the same view; the user stops the sharing, and
the admin can't open them any more. On a desktop window and on a phone's, against the real server and a real
database (`_share_server.py`)."""

import base64
import json
import os
import pathlib
import re
import struct

import pytest
from playwright.async_api import async_playwright

import ada

from .test_feedback_model_view import (
    DESKTOP,
    PHONE,
    _assert_same_view,
    _browser_of,
    _different,
    _drawn,
    _fits,
    _glb,
    running_server,
)
from .test_render_backends import CHROMIUM_ARGS, _command, _until

STORED, DISK = "parts/panel-a.glb", "panel-b.glb"
PADDING = 3_000_000
NARROW = {"width": 360, "height": 800}
SLOW_UPLOAD = {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": 500_000}
#: A folder that gets a picture of each step, for whoever wants to look.
PICTURES = os.environ.get("ADA_TEST_PICTURES")
DROP = """([name, data]) => {
    const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(new File([bytes], name));
    for (const type of ["dragenter", "dragover", "drop"])
        document.body.dispatchEvent(new DragEvent(type, {dataTransfer, bubbles: true, cancelable: true}));
}"""

OPEN = """(path) => fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: '{"kind": "view"}'})
    .then((r) => r.status)"""


@pytest.fixture
def server(tmp_path, monkeypatch):
    if not os.environ.get("ADA_TEST_POSTGRES_URL", "").strip():
        why = "no database for the server: set $ADA_TEST_POSTGRES_URL"
        if os.environ.get("CI"):
            pytest.fail(why)
        pytest.skip(why)
    with running_server("_share_server.py", tmp_path, monkeypatch) as running:
        yield running


def _box_glb(path: pathlib.Path) -> bytes:
    """A box beside the plate of ``_glb``, in a file large enough that its upload takes a while."""
    part = ada.Part("demo") / ada.PrimBox("box", (1002.5, 2000.5, 0.02), (1003.5, 2001.5, 1.0))
    (ada.Assembly("b") / part).to_gltf(path)
    data = path.read_bytes()
    (size,) = struct.unpack_from("<I", data, 12)
    doc = json.loads(data[20 : 20 + size])
    doc["asset"]["extras"] = {"padding": "x" * PADDING}
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    rest = data[20 + size :]
    return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(text) + len(rest), len(text), b"JSON") + text + rest


async def _picture(page, size: dict, name: str) -> None:
    if PICTURES:
        folder = pathlib.Path(PICTURES)
        folder.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=folder / f"{size['width']}x{size['height']}-{name}.png")


async def _targets(page, size: dict) -> None:
    """Every button and box of the sharing is large enough to press."""
    least = 44 if size is PHONE else 24
    found = page.locator(
        "label:has([data-share-model]), [data-share-pick] button, [data-share-jobs] button, [data-stop-sharing], [data-download-copy]"
    )
    for i in range(await found.count()):
        box = await found.nth(i).bounding_box()
        assert box["height"] >= least, await found.nth(i).inner_text()


async def _switch_on(page, server, size: dict) -> None:
    await page.goto(f"{server.base}/admin#issues")
    switch = page.locator("[data-share-switch]")
    await switch.wait_for()
    assert not await switch.is_checked()
    await switch.click()
    await _until(page, switch.is_checked, "the switch on")
    await page.locator("[data-share-settings]").evaluate("(el) => el.scrollIntoView({block: 'start'})")
    await _fits(page, size)
    await _picture(page, size, "8-settings")


async def _share_both(page, size: dict) -> None:
    await page.click("[data-feedback-button]")
    await page.locator("[data-field=category] label", has_text="Question").click()
    await page.fill("[data-field=summary]", "Is the edge of the panel meant to be open?")
    await page.fill("[data-field=what_happened]", "One side has no plate.")
    line = page.locator("[data-feedback-about-line]")
    await line.click()
    boxes = page.locator("[data-share-model]")
    assert await boxes.count() == 2
    assert not [i for i in range(2) if await boxes.nth(i).is_checked()]
    assert "shared" not in await line.inner_text()
    await boxes.first.scroll_into_view_if_needed()
    await _picture(page, size, "1-box-off")
    # The keyboard ticks it as well as the mouse.
    await boxes.nth(0).focus()
    await page.keyboard.press("Space")
    await boxes.nth(1).click()
    assert "all shared" in await line.inner_text()
    await _fits(page, size)
    await _targets(page, size)
    if size is PHONE:
        await page.set_viewport_size(NARROW)
        await _fits(page, NARROW)
        await page.set_viewport_size(size)
    await _picture(page, size, "2-box-on")
    await page.get_by_role("button", name="Send", exact=True).click()
    await page.wait_for_selector("[data-feedback-sent]")


async def _uploaded(page, size: dict) -> None:
    """The upload is cancelled and tried again, and runs, also while the panel is closed, until both are shared."""
    again = page.locator("[data-share-retry]")
    bar = page.get_by_role("progressbar", name=DISK)
    await bar.wait_for()

    async def under_way():
        return 5 < int(await bar.get_attribute("aria-valuenow") or 0) < 95

    await _until(page, under_way, "an upload under way")
    await _fits(page, size)
    await _targets(page, size)
    await _picture(page, size, "3-uploading")
    await page.click("[data-share-cancel]")
    await page.get_by_text("You cancelled the upload.").wait_for()

    async def on_its_way_again():
        # (refused, and offered once more, while the server still holds the first stream)
        if await again.count():
            await again.click()
        return await bar.count() == 1 and await under_way()

    await _until(page, on_its_way_again, "the upload under way again")
    await page.get_by_role("dialog").get_by_role("button", name="Close", exact=True).last.click()
    await page.click("[data-feedback-button]")
    await page.click('[data-feedback-tab="log"]')
    said = page.locator("[data-share-line]")
    await said.wait_for()

    async def both_there():
        if await again.count():
            await again.click()
        return (await said.inner_text()).startswith("2 models shared, not opened yet")

    await _until(page, both_there, "both models shared", 60)


async def _stop(page, size: dict) -> None:
    await page.click("[data-feedback-button]")
    await page.click('[data-feedback-tab="log"]')
    said = page.locator("[data-share-line]")
    await said.wait_for()
    assert re.match(r"2 models shared, opened 2 times, last on ", await said.inner_text())
    await _fits(page, size)
    await _targets(page, size)
    await _picture(page, size, "4-my-feedback")
    await page.click("[data-stop-sharing]")
    question = page.get_by_role("alertdialog", name="Stop sharing the models?")
    await question.wait_for()
    assert "already downloaded can't be called back" in await question.inner_text()
    await _picture(page, size, "5-stop-sharing")
    await question.get_by_role("button", name="Stop sharing").click()
    await page.wait_for_selector("[data-share-line=over]")
    assert (await said.inner_text()).startswith("You stopped sharing the models on ")


@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])
async def test_an_admin_opens_the_models_shared_with_a_report_until_the_sharing_stops(server, tmp_path, size):
    server.ask(f"scopes/user:me/blobs/{STORED}", "member", _glb(tmp_path / "a.glb"))
    dropped = [DISK, base64.b64encode(_box_glb(tmp_path / "b.glb")).decode()]
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        async with _browser_of(browser, server, "admin", size, "three") as page:
            await _switch_on(page, server, size)

        async with _browser_of(browser, server, "member", size, "three") as page:
            await page.goto(f"{server.base}/?scope=user:me&file={STORED}")
            await _drawn(page, size, "three")
            await page.evaluate(DROP, dropped)
            await page.get_by_role("button", name="Open without storing").click()
            await page.get_by_role("dialog").wait_for(state="detached")
            await _command(page, "Section plane X")
            seen = await _drawn(page, size, "three")
            cdp = await page.context.new_cdp_session(page)
            await cdp.send("Network.enable")
            await cdp.send("Network.emulateNetworkConditions", SLOW_UPLOAD)
            await _share_both(page, size)
            await _uploaded(page, size)

        report = server.newest_report()
        shared = server.ask(f"admin/issue-reports/{report['id']}/share", "admin")
        assert {f["name"]: f["state"] for f in shared["files"]} == {"panel-a.glb": "shared", DISK: "shared"}
        assert shared["openings"] == []

        async with _browser_of(browser, server, "admin", size, "three") as page:
            address = f"{server.base}/admin#reports?id={report['id']}"
            await page.goto(address)
            await page.locator("[data-shared-copy]").nth(1).wait_for()
            states = page.locator("[data-model-state]")
            assert [await states.nth(i).get_attribute("data-model-state") for i in range(2)] == ["refused"] * 2
            await _fits(page, size)
            await _targets(page, size)
            await page.locator("[data-reported-models]").scroll_into_view_if_needed()
            await _picture(page, size, "6-report")
            asked = []
            page.on("request", lambda r: asked.append(r.url))
            await page.click("[data-open-as-reported]")
            told = page.get_by_test_id("reported-view")
            await told.wait_for()
            words = await told.inner_text()
            assert "Opened as reported." in words and "The shared copy is opened instead." in words
            await _picture(page, size, "7-copy-opened")
            await told.get_by_role("button", name="Dismiss").click()
            again = await _drawn(page, size, "three")
            assert _different(seen, again) < 0.01, "the view is not the reported one"
            assert sum(url.endswith("/open") for url in asked) == 2
            kept = await page.evaluate("location.href + JSON.stringify([{...localStorage}, {...sessionStorage}])")
            for f in shared["files"]:
                assert f["id"] not in kept
            assert "report:" not in kept and "file=" not in page.url
            assert report["id"] not in await page.locator("body").inner_text()

            await page.goto(address)
            openings = page.locator("[data-share-openings] li")
            await openings.nth(1).wait_for()
            assert "opened panel-" in await openings.first.inner_text()

            async with _browser_of(browser, server, "member", size, "three") as theirs:
                await _stop(theirs, size)

            # The admin's page still has the button: the next read is refused, and that is said.
            before = len(asked)
            await page.click("[data-open-as-reported]")
            await page.get_by_text("The reporter has stopped sharing these models.").first.wait_for()
            assert not [url for url in asked[before:] if "/blobs/" in url or url.endswith("/open")]
            path = f"/api/feedback/{report['id']}/share/files/{shared['files'][0]['id']}/open"
            assert await page.evaluate(OPEN, path) == 410
        await browser.close()

    share = server.ask(f"admin/issue-reports/{report['id']}/share", "admin")
    assert (share["shared"], share["deleted"], share["ended_by"], len(share["openings"])) == (
        False,
        True,
        "reporter",
        2,
    )
    # The report is still there, and so is the view it was made in.
    assert server.newest_report()["id"] == report["id"]
    _assert_same_view(report["model"]["view"], server.newest_report()["model"]["view"])
