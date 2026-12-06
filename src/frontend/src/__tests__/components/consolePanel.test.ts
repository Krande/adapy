/**
 * The Console panel: what the page logs is captured (still reaching the real console), kept to the
 * last CONSOLE_LOG_MAX entries, filtered by level and text -- and the panel is in Ctrl+K's list.
 */

import assert from "node:assert/strict";
import { test } from "node:test";

import { listCommands } from "../../layout/commands";
import { CORE_PANEL_IDS, registerCorePanels } from "../../layout/corePanels";
import { filterConsoleEntries } from "../../components/console/ConsolePanel";
import { placementFor } from "../../layout/panel";
import { getPanel } from "../../layout/registry";
import {
  appendConsoleEntries,
  CONSOLE_LOG_MAX,
  consoleEntriesText,
  consoleEntryText,
  useConsoleLogStore,
  type ConsoleEntry,
} from "../../state/consoleLogStore";
import {
  CONSOLE_MAX_TEXT,
  flushConsoleCapture,
  formatConsoleArg,
  installConsoleCapture,
  recordConsoleEntry,
  resetConsoleCaptureForTests,
} from "../../utils/consoleCapture";

const entry = (id: number, level: ConsoleEntry["level"], text: string): ConsoleEntry => ({ id, t: 0, level, text });

test("the store keeps the newest CONSOLE_LOG_MAX entries", () => {
  useConsoleLogStore.getState().clear();
  appendConsoleEntries(Array.from({ length: CONSOLE_LOG_MAX + 5 }, (_, i) => entry(i, "log", `line ${i}`)));
  const { entries } = useConsoleLogStore.getState();
  assert.equal(entries.length, CONSOLE_LOG_MAX);
  assert.equal(entries[0].text, "line 5");
  useConsoleLogStore.getState().clear();
  assert.equal(useConsoleLogStore.getState().entries.length, 0);
});

test("entries filter by level and, case-insensitively, by text", () => {
  const all = [entry(1, "log", "Loaded model"), entry(2, "warn", "slow MODEL"), entry(3, "error", "boom")];
  assert.deepEqual(
    filterConsoleEntries(all, new Set(["warn", "error"]), "").map((e) => e.id),
    [2, 3],
  );
  assert.deepEqual(
    filterConsoleEntries(all, new Set(["log", "warn", "error"]), "model").map((e) => e.id),
    [1, 2],
  );
});

test("console arguments read as text: errors by name, objects as JSON, cycles marked, size bounded", () => {
  assert.equal(formatConsoleArg("plain"), "plain");
  assert.equal(formatConsoleArg(3), "3");
  assert.equal(formatConsoleArg(undefined), "undefined");
  assert.equal(formatConsoleArg({ a: 1 }), '{"a":1}');
  const cyclic: Record<string, unknown> = { name: "x" };
  cyclic.self = cyclic;
  assert.equal(formatConsoleArg(cyclic), '{"name":"x","self":[circular]}');
  const err = new Error("bad");
  assert.equal(formatConsoleArg(err), "Error: bad");
  // A big typed array is named, not walked; a deep object stops at a depth; a long one is cut.
  assert.equal(formatConsoleArg(new Float32Array(1_000_000)), "Float32Array(1000000)");
  assert.match(formatConsoleArg({ a: { b: { c: { d: { e: 1 } } } } }), /\{…\}/);
  assert.match(formatConsoleArg(Array.from({ length: 100 }, (_, i) => i)), /… 70 more\]$/);
  assert.ok(formatConsoleArg("x".repeat(CONSOLE_MAX_TEXT * 2)).length <= CONSOLE_MAX_TEXT + 1);
  const hostile = { get boom() { throw new Error("getter"); } };
  assert.equal(typeof formatConsoleArg(hostile), "string");
});

test("the capture wraps the console (the original still runs), and catches errors and rejections", () => {
  resetConsoleCaptureForTests();
  useConsoleLogStore.getState().clear();
  const seen: string[] = [];
  const fake = {
    debug: (...a: unknown[]) => seen.push(`debug ${a.join(" ")}`),
    log: (...a: unknown[]) => seen.push(`log ${a.join(" ")}`),
    info: (...a: unknown[]) => seen.push(`info ${a.join(" ")}`),
    warn: (...a: unknown[]) => seen.push(`warn ${a.join(" ")}`),
    error: (...a: unknown[]) => seen.push(`error ${a.join(" ")}`),
  };
  const events = new EventTarget();
  installConsoleCapture(fake as unknown as Console, events);

  fake.log("hello", { n: 1 });
  fake.warn("careful");
  const boom = new Error("kaput");
  fake.error("failed:", boom);
  const thrown = new Error("uncaught one");
  const errorEvent = Object.assign(new Event("error"), { error: thrown, message: "uncaught one", filename: "app.js", lineno: 3, colno: 7 });
  events.dispatchEvent(errorEvent);
  events.dispatchEvent(Object.assign(new Event("unhandledrejection"), { reason: new Error("nobody caught me") }));

  // The real console got every call, unchanged.
  assert.deepEqual(seen.slice(0, 2), ["log hello [object Object]", "warn careful"]);
  // Nothing reaches the store until the batch flushes.
  assert.equal(useConsoleLogStore.getState().entries.length, 0);
  flushConsoleCapture();
  const entries = useConsoleLogStore.getState().entries;
  assert.deepEqual(
    entries.map((e) => [e.level, e.text]),
    [
      ["log", 'hello {"n":1}'],
      ["warn", "careful"],
      ["error", "failed: Error: kaput"],
      ["error", "Uncaught Error: uncaught one (app.js:3:7)"],
      ["error", "Unhandled rejection: Error: nobody caught me"],
    ],
  );
  // Errors carry their stack, for the row's disclosure and the copied text.
  assert.match(entries[2].stack ?? "", /kaput/);
  assert.match(entries[4].stack ?? "", /nobody caught me/);
  assert.match(consoleEntryText(entries[2]), /^\d\d:\d\d:\d\d\.\d{3} ERROR failed: Error: kaput\n.*kaput/s);
  assert.equal(consoleEntriesText(entries).split("\n")[0].endsWith('LOG   hello {"n":1}'), true);
  resetConsoleCaptureForTests();
  useConsoleLogStore.getState().clear();
});

test("what waits for a flush is capped like the store", () => {
  resetConsoleCaptureForTests();
  useConsoleLogStore.getState().clear();
  for (let i = 0; i < CONSOLE_LOG_MAX + 50; i++) recordConsoleEntry("log", `n${i}`);
  flushConsoleCapture();
  const { entries } = useConsoleLogStore.getState();
  assert.equal(entries.length, CONSOLE_LOG_MAX);
  assert.equal(entries[0].text, "n50");
  useConsoleLogStore.getState().clear();
});

test("search matches the stack too", () => {
  const all = [{ ...entry(1, "error", "failed"), stack: "at loadModel (x.ts:1)" }, entry(2, "log", "other")];
  assert.deepEqual(filterConsoleEntries(all, new Set(["error", "log"]), "loadmodel").map((e) => e.id), [1]);
});

test("the Console opens in a window of its own, off by default", () => {
  registerCorePanels();
  assert.equal(useConsoleLogStore.getState().isVisible, false);
  const spec = getPanel(CORE_PANEL_IDS.console);
  assert.ok(spec);
  const at = placementFor(spec, "classic");
  assert.equal(at?.startFloated, true);
  assert.equal(spec.capabilities.fill, true);
});

test("Ctrl+K finds the Console panel", () => {
  registerCorePanels();
  const hit = listCommands().find((c) => c.id === `panel:${CORE_PANEL_IDS.console}`);
  assert.ok(hit, "the Console panel is a palette command");
  assert.equal(hit.label, "Console");
  assert.equal(hit.group, "Panels");
});
