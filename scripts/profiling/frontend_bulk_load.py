"""Time a Sources-tab bulk load in a real Chrome, from the viewer's own load timeline.

Not a test and not run in CI: it needs a running viewer with a collection of published models, a
GPU for the WebGPU viewport, and Chrome. The counted regression tests are in
src/frontend/src/__tests__ (viewport/nativeLoadScaling, viewport/nativeFrameOnDemand,
components/sceneTreeBulkLoadRows, assets/bulkLoadThroughput); this is for the number they cannot
give, the wall time of a whole load.

    pixi run -e tests python scripts/profiling/frontend_bulk_load.py \
        --url http://localhost:5173 --collection NAME [--provider LABEL] \
        [--renderer native|three] [--headed] [--out run.json]

It opens the Sources tab, picks the collection, selects every row listed, presses the "Load N"
button and waits for the load to end. What it reports is read from the page's User Timing measures
``ada-load:*`` (src/frontend/src/utils/scene/loadTimeline.ts): ``bulk`` is the whole load,
``prepare`` / ``download`` / ``insert`` each model's steps, ``native:*`` the WebGPU viewport's share
of an insert. With ``--manual`` it presses nothing: start a bulk load yourself in the window
(implies ``--headed``) and it reports that one.

Reference, 144 models (49.8 M triangles, 941 MB of GLB) from builds already cached, one desktop
GPU, December 2026. A run far above the "after" column is a regression somewhere in the load:

    viewport        before the fixes    after
    native WebGPU   ~90 s               ~46 s  (inserts 38 s of it, 264 ms a model)
    three.js        ~46 s               ~30 s

Before: 28 s was the native scene sorting its object list per model, 7 s the Scene tree
rebuilding its rows per model.
"""

from __future__ import annotations

import argparse
import json
import re
import time

from playwright.sync_api import sync_playwright

CHROME_ARGS = [
    "--enable-unsafe-webgpu",
    "--enable-gpu",
    "--ignore-gpu-blocklist",
    "--js-flags=--max-old-space-size=8192",
]

# Long tasks are recorded from before the app starts.
INIT_SCRIPT = """
window.__longTasks = [];
try {
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) window.__longTasks.push([e.startTime, e.duration]);
  }).observe({type: "longtask", buffered: true});
} catch {}
"""

READ_TIMELINE = """(t0) => ({
  measures: performance.getEntriesByType("measure")
    .filter((e) => e.name.startsWith("ada-load:") && e.startTime >= t0)
    .map((e) => ({phase: e.name.slice(9), start: e.startTime - t0, ms: e.duration, model: e.detail ?? null})),
  longTasks: window.__longTasks.filter(([s]) => s >= t0).map(([s, d]) => [s - t0, d]),
})"""

BULK_DONE = """(t0) => performance.getEntriesByType("measure")
  .some((e) => e.name === "ada-load:bulk" && e.startTime >= t0)"""


def select_all_and_load(page, collection: str, provider: str | None) -> str:
    """Select every row of `collection` in the Sources tab and press its Load button; the button's text."""
    page.get_by_title(re.compile(r"^Show selection tree")).click()
    page.get_by_text("Sources", exact=True).click()
    page.get_by_label("Collection", exact=True).select_option(label=collection)
    rows = page.locator('div[title^="/"]')
    rows.first.wait_for(timeout=60_000)
    page.wait_for_timeout(3000)
    rows.first.click()
    # The list is virtual: its last row exists once it is scrolled to.
    page.evaluate(
        """() => {
      let el = document.querySelector('div[title^="/"]');
      const scrolls = (e) => e.scrollHeight > e.clientHeight + 20 && getComputedStyle(e).overflowY !== "visible";
      while (el && !scrolls(el)) el = el.parentElement;
      if (el) el.scrollTop = el.scrollHeight;
    }"""
    )
    page.wait_for_timeout(800)
    rows.last.click(modifiers=["Shift"])
    name = re.compile(rf"^Load \d+ · {re.escape(provider)}" if provider else r"^Load \d+")
    button = page.get_by_role("button", name=name).first
    button.wait_for(timeout=30_000)
    text = button.inner_text()
    page.wait_for_timeout(1500)
    button.click()
    return text


def summarise(timeline: dict) -> list[str]:
    by_phase: dict[str, list[float]] = {}
    for m in timeline["measures"]:
        by_phase.setdefault(m["phase"], []).append(m["ms"])
    bulk = by_phase.get("bulk", [None])[0]
    lines = [f"END-TO-END bulk: {bulk / 1000:.1f} s" if bulk is not None else "END-TO-END bulk: NOT FINISHED"]
    lines.append(f"{'phase':<20} {'n':>4} {'sum(s)':>8} {'mean(ms)':>9} {'max(ms)':>9}")
    for phase, ms in sorted(by_phase.items(), key=lambda kv: -sum(kv[1])):
        lines.append(f"{phase:<20} {len(ms):>4} {sum(ms) / 1000:>8.1f} {sum(ms) / len(ms):>9.0f} {max(ms):>9.0f}")
    long = [d for s, d in timeline["longTasks"] if bulk is None or s <= bulk]
    lines.append(f"long tasks (>50 ms): {len(long)}, sum {sum(long) / 1000:.1f} s, max {max(long, default=0):.0f} ms")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True, help="the viewer, e.g. http://localhost:5173")
    ap.add_argument("--collection", help="the Sources-tab collection to load all of (its label)")
    ap.add_argument("--provider", help="the provider named on the Load button, when several offer one")
    ap.add_argument("--renderer", choices=["native", "three"], default="native")
    ap.add_argument("--manual", action="store_true", help="press nothing: report the bulk load started by hand")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--timeout-min", type=float, default=12)
    ap.add_argument("--out", help="write the raw timeline here as JSON")
    args = ap.parse_args()
    if not args.manual and not args.collection:
        ap.error("--collection is needed unless --manual")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=not (args.headed or args.manual), args=CHROME_ARGS)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.add_init_script(INIT_SCRIPT)
        sep = "&" if "?" in args.url else "?"
        page.goto(f"{args.url}{sep}renderer={args.renderer}", wait_until="load")
        if args.renderer == "native":
            page.wait_for_function("() => document.documentElement.dataset.nativeViewport === 'active'", timeout=90_000)
        else:
            page.wait_for_timeout(6000)
        t0 = page.evaluate("() => performance.now()")
        if args.manual:
            started = "a bulk load started by hand"
        else:
            started = select_all_and_load(page, args.collection, args.provider)
        deadline = time.monotonic() + args.timeout_min * 60
        while time.monotonic() < deadline and not page.evaluate(BULK_DONE, t0):
            page.wait_for_timeout(250)
        # What follows the load (panels, frames) is on the timeline too.
        page.wait_for_timeout(3000)
        timeline = page.evaluate(READ_TIMELINE, t0)
        browser.close()

    print(f"# renderer={args.renderer}  {started}")
    print("\n".join(summarise(timeline)))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"renderer": args.renderer, "started": started, **timeline}, f)
    return 0 if any(m["phase"] == "bulk" for m in timeline["measures"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
