import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import { JOB_INACTIVITY_MS, JOB_MAX_MS, startJobWatchdog } from "../../utils/pyodide/jobWatchdog";

/** Virtual timers: ``advance(ms)`` fires what falls due, in order. */
function clock() {
  let now = 0;
  let nextId = 1;
  const timers = new Map<number, { at: number; fn: () => void }>();
  return {
    setTimer: (fn: () => void, ms: number) => {
      const id = nextId++;
      timers.set(id, { at: now + ms, fn });
      return id;
    },
    clearTimer: (h: unknown) => {
      timers.delete(h as number);
    },
    advance(ms: number) {
      const end = now + ms;
      for (;;) {
        const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].fn();
      }
      now = end;
    },
    pending: () => timers.size,
  };
}

describe("Pyodide job inactivity watchdog", () => {
  it("defaults to two minutes of silence and a two-hour cap", () => {
    assert.equal(JOB_INACTIVITY_MS, 120_000);
    assert.equal(JOB_MAX_MS, 2 * 60 * 60 * 1000);
  });

  it("progress resets the timer: a job that keeps reporting is never killed for silence", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, inactivityMs: 1000, maxMs: 1e9 });
    for (let i = 0; i < 50; i++) {
      c.advance(900);
      w.touch();
    }
    assert.deepEqual(expired, []);
    // 45 s of honest work: long past one inactivity window, and still alive.
    c.advance(900);
    assert.deepEqual(expired, []);
  });

  it("a silent job is killed after the inactivity window", () => {
    const c = clock();
    const expired: string[] = [];
    startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, inactivityMs: 1000, maxMs: 1e9 });
    c.advance(999);
    assert.deepEqual(expired, []);
    c.advance(1);
    assert.equal(expired.length, 1);
    assert.match(expired[0], /wasm conversion made no progress for 1s; worker terminated/);
  });

  it("a job silent after some progress is killed one window after its last report", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "plugin job", ...c, inactivityMs: 1000, maxMs: 1e9 });
    c.advance(800);
    w.touch();
    c.advance(999);
    assert.deepEqual(expired, []);
    c.advance(1);
    assert.equal(expired.length, 1);
    assert.match(expired[0], /plugin job/);
  });

  it("a finished job clears its timers: nothing fires later, touch is a no-op", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "core job", ...c, inactivityMs: 1000, maxMs: 5000 });
    c.advance(500);
    w.clear();
    assert.equal(c.pending(), 0);
    w.touch();
    assert.equal(c.pending(), 0);
    c.advance(10_000);
    assert.deepEqual(expired, []);
  });

  it("the absolute cap still ends a job that reports forever", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, inactivityMs: 1000, maxMs: 60_000 });
    for (let i = 0; i < 100 && expired.length === 0; i++) {
      c.advance(900);
      w.touch();
    }
    assert.equal(expired.length, 1);
    assert.match(expired[0], /exceeded 1 min; worker terminated/);
    assert.equal(c.pending(), 0);
  });

  it("expires once, whichever timer fires first", () => {
    const c = clock();
    const expired: string[] = [];
    startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, inactivityMs: 1000, maxMs: 1000 });
    c.advance(5000);
    assert.equal(expired.length, 1);
  });
});

describe("Pyodide converter wiring", () => {
  const src = fs.readFileSync(path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_converter.ts"), "utf8");

  it("has no fixed wall-clock job timer left", () => {
    assert.doesNotMatch(src, /JOB_TIMEOUT_MS/);
    assert.doesNotMatch(src, /setTimeout\(\s*\(\) => fail/);
  });

  it("watches the conversion, plugin and core jobs, and every worker message touches the watchdog", () => {
    for (const label of ["conversion", "plugin job", "core job"]) {
      assert.match(src, new RegExp(`startJobWatchdog\\(\\(message\\) => fail\\(message, true\\), \\{label: "${label}"\\}\\)`));
    }
    assert.equal((src.match(/const data = e\.data;\s*(\/\/[^\n]*\n\s*)?watchdog\.touch\(\);/g) || []).length, 3);
    assert.equal((src.match(/watchdog\.clear\(\);/g) || []).length, 3);
  });
});

describe("Pyodide worker install progress", () => {
  const src = fs
    .readFileSync(path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js"), "utf8")
    .replace(/\r\n/g, "\n");
  // The worker's own log/loadPackages/logDone, run against a stand-in pyodide and postMessage.
  const start = src.indexOf("function log(");
  const helpers = src.slice(start, src.indexOf("\n}\n", src.indexOf("async function logDone(", start)) + 3);

  function load(loadPackage: (names: string[], opts: Record<string, (m: string) => void>) => Promise<void>) {
    const posted: { type: string; message: string }[] = [];
    const self = { postMessage: (m: { type: string; message: string }) => posted.push(m) };
    const make = new Function("self", "pyodide", `${helpers}; return {loadPackages, logDone};`);
    return { posted, ...(make(self, { loadPackage }) as { loadPackages: (n: string[]) => Promise<void>; logDone: (l: string, s: () => Promise<unknown>) => Promise<unknown> }) };
  }

  it("posts Pyodide's per-package lines and errors, which the watchdog counts as progress", async () => {
    const w = load(async (names, opts) => {
      for (const n of names) opts.messageCallback(`Loading ${n}`);
      opts.errorCallback("a warning");
    });
    await w.loadPackages(["pandas", "scipy"]);
    assert.deepEqual(
      w.posted.map((m) => [m.type, m.message]),
      [["log", "Loading pandas"], ["log", "Loading scipy"], ["log", "a warning"]],
    );
  });

  it("posts a line when a long install step finishes", async () => {
    const w = load(async () => {});
    assert.equal(await w.logDone("Installing trimesh", async () => 7), 7);
    assert.equal(w.posted.length, 1);
    assert.match(w.posted[0].message, /^Installing trimesh done in \d+\.\d s$/);
  });

  it("loads every package through the logging helper", () => {
    assert.equal((src.match(/pyodide\.loadPackage\(/g) || []).length, 1);
    assert.match(src, /return pyodide\.loadPackage\(names, LOAD_PACKAGE_LOGGING\);/);
    assert.match(src, /const LOAD_PACKAGE_LOGGING = \{messageCallback: log, errorCallback: log\};/);
  });
});
