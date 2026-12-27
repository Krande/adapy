"""What happened to a test's pages that a picture of them cannot tell: a lost WebGL context or WebGPU
device shows an empty view, as a fault in the viewer would. A failed test's message ends with a line that
says whether it happened, and when (conftest.py adds it), so no test has to ask.

The record is kept here, on the Python side: it outlives a reload, and reading it asks the browser nothing,
so it works when the page or the browser is gone.
"""

from __future__ import annotations

import json
import time

from playwright.async_api import ConsoleMessage, Page

_MARK = "[browser-record]"

# Counts the page's WebGL contexts (`window.__webglContexts`), and reports on the console what becomes of
# them and of its WebGPU devices. The two context events do not bubble, so each canvas has its own
# listeners, which also covers a canvas outside the document. A device the page destroys itself is not a
# loss. Contexts and devices made in a worker are not seen.
COUNT_WEBGL = (
    """
(() => {
    window.__webglContexts = 0;
    const report = (what, detail) =>
        console.debug("%s", JSON.stringify({what, detail, at: Date.now()}));
    const watched = new WeakSet();
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
        if (String(kind).startsWith("webgl")) {
            window.__webglContexts++;
            if (!watched.has(this)) {
                watched.add(this);
                const canvas = () => `canvas ${this.width}x${this.height}` +
                    (this.isConnected ? "" : " outside the document");
                this.addEventListener("webglcontextlost", () => report("lost", canvas()));
                this.addEventListener("webglcontextrestored", () => report("restored", canvas()));
                report("context");
            }
        }
        return getContext.call(this, kind, ...rest);
    };
    if (window.GPUAdapter) {
        const requestDevice = GPUAdapter.prototype.requestDevice;
        GPUAdapter.prototype.requestDevice = async function (...args) {
            const device = await requestDevice.apply(this, args);
            device.lost.then((info) => {
                if (info.reason !== "destroyed") report("device", info.message || info.reason);
            });
            return device;
        };
    }
})();
"""
    % _MARK
)


class _PageRecord:
    def __init__(self) -> None:
        self.opened = time.time()
        self.contexts = 0
        self.closing = False  # the test is closing the page itself
        self.events: list[str] = []

    def add(self, what: str, at: float | None = None) -> None:
        since = (time.time() if at is None else at) - self.opened
        self.events.append(f"{what} at {max(since, 0.0):.1f} s")

    def on_console(self, message: ConsoleMessage) -> None:
        if not message.text.startswith(_MARK):
            return
        event = json.loads(message.text[len(_MARK) :])
        what, detail = event["what"], event.get("detail")
        if what == "context":
            self.contexts += 1
            return
        what = {"lost": "WebGL context lost", "restored": "WebGL context restored", "device": "WebGPU device lost"}[
            what
        ]
        self.add(f"{what} ({detail})", event["at"] / 1000)

    def summary(self) -> str:
        said = list(self.events)
        if not any(e.startswith("WebGL context lost") for e in said):
            said.insert(0, f"no WebGL context was lost ({self.contexts} watched)")
        if not any(e.startswith("WebGPU device lost") for e in said):
            said.append("no WebGPU device was lost")
        if not any(e.startswith("the page") for e in said):
            said.append("the page did not crash or close early")
        return ", ".join(said)


_pages: list[_PageRecord] = []


async def watch_page(page: Page) -> None:
    """Record what happens to `page` from now on (call before ``goto``)."""
    record = _PageRecord()
    _pages.append(record)
    page.on("console", record.on_console)
    page.on("crash", lambda _: record.add("the page crashed"))
    page.on("close", lambda _: None if record.closing else record.add("the page closed early"))

    # A close the test asks for, of the page or its browser, is not an early one.
    def announced(close):
        async def closing(*args, **kwargs):
            record.closing = True
            await close(*args, **kwargs)

        return closing

    page.close = announced(page.close)
    browser = page.context.browser
    browser.close = announced(browser.close)
    await page.add_init_script(COUNT_WEBGL)


def forget_pages() -> None:
    _pages.clear()


def note_on(failure: BaseException) -> None:
    """Add the line about the pages watched since `forget_pages` to `failure`'s message, if any were."""
    if not _pages:
        return
    said = [p.summary() for p in _pages]
    if len(said) > 1:
        said = [f"page {i}: {line}" for i, line in enumerate(said, 1)]
    failure.add_note(f"Browser record (seconds since the page opened): {'; '.join(said)}.")
