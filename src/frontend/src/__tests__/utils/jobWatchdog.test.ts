import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import { JOB_INACTIVITY_MS, JOB_MAX_MS, PHASE_BUDGETS, startJobWatchdog } from "../../utils/pyodide/jobWatchdog";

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

describe("Pyodide job watchdog: phases and the heartbeat", () => {
  const install = { kind: "install" as const, label: "Loading pandas, pytz, scipy" };
  const importing = { kind: "import" as const, label: "Registering engine-plugin" };

  it("installs keep the two-minute window (they can beat); first imports get longer; beats count for 15 min", () => {
    assert.equal(PHASE_BUDGETS.install.inactivityMs, JOB_INACTIVITY_MS);
    assert.ok(PHASE_BUDGETS.import.inactivityMs > JOB_INACTIVITY_MS);
    assert.equal(PHASE_BUDGETS.install.heartbeatMs, 15 * 60 * 1000);
  });

  // An e2e run in CI: the Excel export's compile posted "Loading pandas, pytz, scipy" (Pyodide's
  // own line as one loadPackage starts) and nothing more for 120 s, and was killed mid-install.
  it("replays that run: one silent loadPackage past the window is killed, and the message names it", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c });
    c.advance(35_000);
    w.hear({ type: "phase", phase: install });
    w.hear({ type: "log", message: "Loading pandas, pytz, scipy" });
    c.advance(JOB_INACTIVITY_MS);
    assert.deepEqual(expired, [
      'wasm conversion made no progress for 120s in "Loading pandas, pytz, scipy"; worker terminated',
    ]);
  });

  it("the same install, heartbeating, lives through it", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c });
    w.hear({ type: "phase", phase: install });
    for (let t = 10_000; t <= 300_000; t += 10_000) {
      c.advance(10_000);
      w.hear({ type: "heartbeat", phase: install, elapsedMs: t });
    }
    w.hear({ type: "log", message: "Loaded pandas, pytz, scipy" });
    w.hear({ type: "phase", phase: null });
    assert.deepEqual(expired, []);
    // Back in the compute: the plain window again.
    c.advance(JOB_INACTIVITY_MS);
    assert.equal(expired.length, 1);
    assert.match(expired[0], /made no progress for 120s after "Loaded pandas, pytz, scipy"/);
  });

  // The user's run: downloads finished 33 s in, then the unpack/link held the worker's event
  // loop. Named "Installing ... (downloads done)" (an import-kind phase) it gets the longer
  // window, and a hang there is still caught, by name.
  it("replays the user's run: an install past its downloads gets the longer window", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, maxMs: 1e9 });
    const tail = { kind: "import" as const, label: "Installing pandas, scipy (downloads done)" };
    w.hear({ type: "phase", phase: { kind: "install", label: "Loading pandas, scipy" } });
    c.advance(33_000);
    w.hear({ type: "log", message: "Downloaded scipy-1.14.1.whl (16.4 MB in 33.0 s)" });
    w.hear({ type: "phase", phase: tail });
    c.advance(JOB_INACTIVITY_MS + 30_000);
    assert.deepEqual(expired, []);
    c.advance(PHASE_BUDGETS.import.inactivityMs);
    assert.deepEqual(expired, [
      'wasm conversion made no progress for 300s in "Installing pandas, scipy (downloads done)"; worker terminated',
    ]);
  });

  it("a stalled download is named by the phase's last line: what arrived and what is still coming", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c });
    w.hear({ type: "phase", phase: install });
    w.hear({ type: "log", message: "Downloaded pandas-2.3.3.whl (4.5 MB in 1.0 s); still downloading: scipy-1.14.1.whl" });
    c.advance(JOB_INACTIVITY_MS);
    assert.match(
      expired[0],
      /in "Loading pandas, pytz, scipy" \(last: "Downloaded pandas-2\.3\.3\.whl \(4\.5 MB in 1\.0 s\); still downloading: scipy-1\.14\.1\.whl"\); worker terminated$/,
    );
  });

  // A compile posted right after login waits for the prewarm's stack under way (it joins that
  // install): the prewarm's lines, phases and beats are the job's progress, its unpack (an
  // import-kind phase that cannot beat) gets the longer window, and the job is never killed.
  it("a job waiting behind the prewarm's install is not killed while that install goes on", () => {
    const c = clock();
    const expired: string[] = [];
    const prewarm = { kind: "install" as const, label: "Loading pydantic, Pillow" };
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, initialPhase: prewarm });
    w.hear({ type: "log", message: "A job arrived during the background install of the procedural stack; the rest of the prewarm waits for it" });
    for (let t = 10_000; t <= 90_000; t += 10_000) {
      c.advance(10_000);
      w.hear({ type: "heartbeat", phase: prewarm, elapsedMs: t });
    }
    w.hear({ type: "log", message: "Downloaded pydantic_core-2.41.5.whl (1.4 MB in 80.0 s)" });
    w.hear({ type: "phase", phase: { kind: "import", label: "Installing pydantic, Pillow (downloads done)" } });
    c.advance(200_000); // the unpack, silent
    const adacpp = { kind: "install" as const, label: "Fetching adacpp wasm wheel" };
    w.hear({ type: "phase", phase: adacpp });
    for (let t = 10_000; t <= 120_000; t += 10_000) {
      c.advance(10_000);
      w.hear({ type: "heartbeat", phase: adacpp, elapsedMs: t });
    }
    assert.deepEqual(expired, []);
  });

  it("heartbeats past their phase's budget no longer count: a download stalled for good is still caught", () => {
    const c = clock();
    const expired: string[] = [];
    const budgets = { install: { inactivityMs: 1000, heartbeatMs: 5000 } };
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, phaseBudgets: budgets, maxMs: 1e9 });
    w.hear({ type: "phase", phase: install });
    let t = 0;
    for (; t < 20_000 && expired.length === 0; t += 500) {
      c.advance(500);
      w.hear({ type: "heartbeat", phase: install, elapsedMs: t + 500 });
    }
    assert.equal(expired.length, 1);
    // The last beat that counted was within 5 s, so it dies one window after it.
    assert.ok(t <= 6500, `expired at ${t} ms`);
    assert.match(expired[0], /in "Loading pandas, pytz, scipy" \(still running after 5s\); worker terminated/);
  });

  it("a first import (which cannot beat) gets its phase's longer window, and the plain one after", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "plugin job", ...c, maxMs: 1e9 });
    w.hear({ type: "phase", phase: importing });
    c.advance(PHASE_BUDGETS.import.inactivityMs - 1);
    assert.deepEqual(expired, []);
    w.hear({ type: "phase", phase: null });
    c.advance(JOB_INACTIVITY_MS - 1);
    assert.deepEqual(expired, []);
    c.advance(1);
    assert.equal(expired.length, 1);
  });

  it("a stuck import is still killed, by name", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "plugin job", ...c, maxMs: 1e9 });
    w.hear({ type: "phase", phase: importing });
    c.advance(PHASE_BUDGETS.import.inactivityMs);
    assert.deepEqual(expired, [
      'wasm plugin job made no progress for 300s in "Registering engine-plugin"; worker terminated',
    ]);
  });

  it("beats of a phase begun before the job was watched (a prewarm install it waits behind) count", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, maxMs: 1e9 });
    for (let t = 1; t <= 30; t++) {
      c.advance(10_000);
      w.hear({ type: "heartbeat", phase: install, elapsedMs: 60_000 + t * 10_000 });
    }
    assert.deepEqual(expired, []);
  });

  // A job posted while the prewarm is inside a synchronous import (a plugin's register hook, the
  // IFC stack's first imports): that phase was announced before the job was watched, it cannot
  // beat, and the worker cannot even read the job's message until it ends. Seeded with the
  // worker's phase, the job gets the import's window, not the plain two minutes.
  it("a job posted during a prewarm's import gets the import's window from the start", () => {
    for (const seeded of [true, false]) {
      const c = clock();
      const expired: string[] = [];
      const w = startJobWatchdog((m) => expired.push(m), {
        label: "plugin job",
        ...c,
        maxMs: 1e9,
        ...(seeded ? { initialPhase: importing } : {}),
      });
      c.advance(JOB_INACTIVITY_MS + 30_000);
      if (!seeded) {
        assert.equal(expired.length, 1, "unseeded: killed after the plain window, mid-import");
        continue;
      }
      assert.deepEqual(expired, []);
      // The import ends; the job's own steps follow under the plain window again.
      w.hear({ type: "phase", phase: null });
      c.advance(JOB_INACTIVITY_MS - 1);
      assert.deepEqual(expired, []);
      c.advance(1);
      assert.equal(expired.length, 1);
    }
  });

  it("a seeded phase that is stuck is still caught, by name; a malformed seed is ignored", () => {
    const c = clock();
    const expired: string[] = [];
    startJobWatchdog((m) => expired.push(m), { label: "plugin job", ...c, maxMs: 1e9, initialPhase: importing });
    c.advance(PHASE_BUDGETS.import.inactivityMs);
    assert.match(expired[0] ?? "", /in "Registering engine-plugin"; worker terminated/);
    const c2 = clock();
    const expired2: string[] = [];
    startJobWatchdog((m) => expired2.push(m), {
      label: "plugin job",
      ...c2,
      maxMs: 1e9,
      initialPhase: { kind: "nap", label: "x" } as never,
    });
    c2.advance(JOB_INACTIVITY_MS);
    assert.equal(expired2.length, 1);
  });

  it("the absolute cap still holds over heartbeats", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, maxMs: 60_000 });
    w.hear({ type: "phase", phase: install });
    for (let t = 1; t <= 10 && expired.length === 0; t++) {
      c.advance(10_000);
      w.hear({ type: "heartbeat", phase: install, elapsedMs: t * 10_000 });
    }
    assert.equal(expired.length, 1);
    assert.match(expired[0], /exceeded 1 min/);
  });

  it("ignores malformed phase messages as phases, but still counts them as the worker speaking", () => {
    const c = clock();
    const expired: string[] = [];
    const w = startJobWatchdog((m) => expired.push(m), { label: "conversion", ...c, inactivityMs: 1000, maxMs: 1e9 });
    c.advance(900);
    w.hear({ type: "heartbeat", phase: { kind: "nap", label: "x" }, elapsedMs: 1 });
    c.advance(900);
    assert.deepEqual(expired, []);
    w.hear({ type: "phase", phase: "nonsense" });
    c.advance(999);
    assert.deepEqual(expired, []);
    c.advance(1);
    assert.equal(expired.length, 1);
  });
});

describe("Pyodide converter wiring", () => {
  const src = fs.readFileSync(path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_converter.ts"), "utf8");

  it("has no fixed wall-clock job timer left", () => {
    assert.doesNotMatch(src, /JOB_TIMEOUT_MS/);
    assert.doesNotMatch(src, /setTimeout\(\s*\(\) => fail/);
  });

  it("watches the conversion, plugin and core jobs, and every worker message reaches the watchdog", () => {
    for (const label of ["conversion", "plugin job", "core job"]) {
      assert.match(src, new RegExp(`watchJob\\(worker, \\(message\\) => fail\\(message, true\\), \\{label: "${label}"\\}\\)`));
    }
    // ... each watchdog starting from the phase the worker is already in (a prewarm's step).
    assert.match(src, /return startJobWatchdog\(onExpire, \{\.\.\.opts, initialPhase: workerPhases\.get\(worker\) \?\? null\}\);/);
    assert.match(src, /trackWorkerPhase\(worker\);/);
    // hear(): heartbeats and phase changes are told apart from progress (see the phase tests).
    assert.equal((src.match(/const data = e\.data;\s*(\/\/[^\n]*\n\s*)*watchdog\.hear\(data\);/g) || []).length, 3);
    assert.doesNotMatch(src, /watchdog\.touch\(\)/);
    assert.equal((src.match(/watchdog\.clear\(\);/g) || []).length, 3);
  });
});

describe("Pyodide worker install progress", () => {
  const src = fs
    .readFileSync(path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js"), "utf8")
    .replace(/\r\n/g, "\n");
  // The worker's own log ... loadPackages, logDone, verifyImports (and the phase/heartbeat
  // helpers between them), run against a stand-in pyodide and postMessage.
  const start = src.indexOf("function log(");
  const helpers = src.slice(start, src.indexOf("\n}\n", src.indexOf("function verifyImports(", start)) + 3);
  assert.match(helpers, /\nconst HEARTBEAT_MS = 10_000;\n/);
  const gateSrc = src.slice(src.indexOf("function createJobGate("), src.indexOf("\n}\n", src.indexOf("function createJobGate(")) + 3);

  type Posted = { type: string; message?: string; phase?: { kind: string; label: string } | null; elapsedMs?: number };
  type Worker = {
    posted: Posted[];
    loadPackages: (n: string[]) => Promise<void>;
    logDone: (l: string, s: () => Promise<unknown>, kind?: string) => Promise<unknown>;
    inPhase: (k: string, l: string, s: () => Promise<unknown>) => Promise<unknown>;
    verifyImports: (l: string, code: string) => Promise<unknown>;
    createJobGate: () => { started(): void; ended(): void; wait(id?: string): Promise<void> };
    prefetchFiles: (files: { url: string; file: string }[], opts?: { foreground?: boolean }) => void;
    watchPackageDownloads: () => void;
    jobGate: { started(): void; ended(): void; active(): number };
  };

  function load(
    loadPackage: (names: string[], opts: Record<string, (m: string) => void>) => Promise<unknown>,
    {
      heartbeatMs = 10_000,
      onPost,
      fetch,
    }: { heartbeatMs?: number; onPost?: (m: Posted) => void; fetch?: (input: unknown, init?: unknown) => Promise<Response> } = {},
  ): Worker & { self: { fetch?: (input: unknown, init?: unknown) => Promise<Response> } } {
    const posted: Posted[] = [];
    const self = {
      postMessage: (m: Posted) => {
        posted.push(m);
        onPost?.(m);
      },
      fetch,
    };
    const code = helpers.replace("const HEARTBEAT_MS = 10_000;", `const HEARTBEAT_MS = ${heartbeatMs};`);
    const make = new Function(
      "self",
      "pyodide",
      `${code}\n${gateSrc}\nconst jobGate = createJobGate();\n` +
        `return {loadPackages, logDone, inPhase, verifyImports, createJobGate, prefetchFiles, watchPackageDownloads, jobGate};`,
    );
    const runPythonAsync = async () => undefined;
    return { posted, self, ...(make(self, { loadPackage, runPythonAsync }) as Omit<Worker, "posted">) };
  }

  // A user's pm-engine compile: every wheel arrived (ingress log), then loadPackage's unpack and
  // link held the event loop, the heartbeat fell silent, and the 120 s install window killed it.
  it("reports each package download, then names the install once the downloads are in", async () => {
    const sizes: Record<string, number> = { "pandas-2.3.3.whl": 4_493_372, "scipy-1.14.1.whl": 16_426_457 };
    let w!: ReturnType<typeof load>;
    w = load(
      async (names) => {
        // Pyodide fetches through the worker's global fetch, with a URL object.
        const file = (n: string) => Object.keys(sizes).find((k) => k.startsWith(`${n}-`))!;
        await Promise.all(names.map((n) => w.self.fetch!(new URL(`https://studio/wheels/${file(n)}`))));
      },
      { fetch: async (input) => new Response(new Uint8Array(sizes[String(input).split("/").pop()!] ?? 1)) },
    );
    await w.loadPackages(["pandas", "scipy"]);
    const lines = w.posted.filter((m) => m.type === "log").map((m) => m.message!);
    assert.equal(lines.length, 2);
    assert.match(lines[0], /^Downloaded (pandas|scipy)-[\d.]+\.whl \((4\.5|16\.4) MB in \d+\.\d s\); still downloading: /);
    assert.match(lines[1], /^Downloaded (pandas|scipy)-[\d.]+\.whl \((4\.5|16\.4) MB in \d+\.\d s\)$/);
    const phases = w.posted.filter((m) => m.type === "phase").map((m) => m.phase && `${m.phase.kind}:${m.phase.label}`);
    assert.deepEqual(phases, [
      "install:Loading pandas, scipy",
      "import:Installing pandas, scipy (downloads done)",
      null,
    ]);
  });

  it("a failed download is posted with its HTTP status; other fetches pass through untouched", async () => {
    const seen: string[] = [];
    let w!: ReturnType<typeof load>;
    w = load(
      async () => {
        const r = await w.self.fetch!("https://cdn/full/scipy-1.14.1-cp313.whl", { integrity: "sha256-x" });
        assert.equal(r.status, 403);
        await w.self.fetch!("https://studio/api/me");
      },
      {
        fetch: async (input) => {
          seen.push(String(input));
          return String(input).endsWith(".whl") ? new Response("blocked", { status: 403, statusText: "Forbidden" }) : new Response("{}");
        },
      },
    );
    await w.loadPackages(["scipy"]);
    const lines = w.posted.filter((m) => m.type === "log").map((m) => m.message!);
    assert.deepEqual(seen, ["https://cdn/full/scipy-1.14.1-cp313.whl", "https://studio/api/me"]);
    assert.equal(lines.length, 1);
    assert.match(lines[0], /^Download of scipy-1\.14\.1-cp313\.whl failed: HTTP 403 Forbidden after \d+\.\d s$/);
    // Nothing downloaded: the phase keeps its install name and window.
    assert.ok(!w.posted.some((m) => m.type === "phase" && m.phase?.kind === "import"));
  });

  const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

  // PREFETCH: a prewarm downloads its files up front, a few at a time; the install that asks for
  // one later gets the held bytes, not a second download.
  const sha256Integrity = async (bytes: Uint8Array) =>
    `sha256-${Buffer.from(await crypto.subtle.digest("SHA-256", bytes)).toString("base64")}`;
  function server(files: Record<string, Uint8Array>, delayMs = 5) {
    const hits: Record<string, number> = {};
    const fetch = async (input: unknown) => {
      const url = String(input);
      hits[url] = (hits[url] ?? 0) + 1;
      await sleep(delayMs);
      const body = files[url];
      return body ? new Response(body) : new Response("missing", { status: 404, statusText: "Not Found" });
    };
    return { fetch, hits };
  }
  const bytesOf = (n: number, fill: number) => new Uint8Array(n).fill(fill);

  // Five at a time is the prefetch's own limit. A file the install asks for before its turn is started at
  // once, past that limit: the install would otherwise wait behind files it doesn't need yet.
  it("prefetches five at a time; the install gets the files held or under way, and starts the queued ones at once", async () => {
    const files: Record<string, Uint8Array> = {};
    for (let i = 0; i < 8; i++) files[`http://localhost/wheels/p${i}-1.0-py3-none-any.whl`] = bytesOf(1000 + i, i);
    const urls = Object.keys(files);
    const started: string[] = [];
    const answer = new Map<string, () => void>();
    let w!: ReturnType<typeof load>;
    w = load(
      async () => {
        // What Pyodide does: fetch every file of the load, with the lock's integrity.
        const integrities = await Promise.all(urls.map((url) => sha256Integrity(files[url])));
        const asked = urls.map((url, i) => w.self.fetch!(new URL(url), { integrity: integrities[i] }));
        assert.deepEqual(started, urls, "the queued files are started as soon as they are asked for");
        for (const url of urls.slice(1)) answer.get(url)!();
        for (const [i, r] of (await Promise.all(asked)).entries()) assert.deepEqual(new Uint8Array(await r.arrayBuffer()), files[urls[i]]);
      },
      {
        fetch: (input) => {
          const url = String(input);
          started.push(url);
          return new Promise((r) => answer.set(url, () => r(new Response(files[url] as BodyInit))));
        },
      },
    );
    w.watchPackageDownloads();
    const list = urls.map((url) => ({ url, file: url.split("/").pop()! }));
    w.prefetchFiles(list);
    w.prefetchFiles(list); // asked twice (a prewarm and a job's stack): still once
    assert.deepEqual(started, urls.slice(0, 5));
    // One is in: the next begins, and only that one.
    answer.get(urls[0])!();
    while (started.length < 6) await new Promise((r) => setImmediate(r));
    assert.deepEqual(started, urls.slice(0, 6));
    await w.loadPackages(["p0", "p1"]);
    assert.deepEqual(started, urls, "each file is downloaded once");
    const lines = w.posted.filter((m) => m.type === "log" && m.message!.startsWith("Downloaded")).length;
    assert.equal(lines, 8, "each download posted once");
    // The install's own downloads were all in: its phase is named for its install.
    assert.ok(w.posted.some((m) => m.type === "phase" && m.phase?.label === "Installing p0, p1 (downloads done)"));
  });

  it("a file its install fetched first is not prefetched again (the prefetch plan comes after the lock is read)", async () => {
    const url = "http://localhost/wheels/s-1.0-py3-none-any.whl";
    const srv = server({ [url]: bytesOf(32, 1) });
    let w!: ReturnType<typeof load>;
    w = load(async () => void (await w.self.fetch!(url)), { fetch: srv.fetch });
    await w.loadPackages(["s"]);
    w.prefetchFiles([{ url, file: "s-1.0-py3-none-any.whl" }]);
    await sleep(20);
    assert.equal(srv.hits[url], 1);
  });

  it("a held file that fails its integrity is downloaded again; a failed prefetch leaves the asker its own download", async () => {
    const good = bytesOf(64, 7);
    const url = "http://localhost/wheels/q-1.0-py3-none-any.whl";
    const missing = "http://localhost/wheels/gone-1.0-py3-none-any.whl";
    let served = bytesOf(64, 9); // the first answer is not what the lock says
    const hits: string[] = [];
    let w!: ReturnType<typeof load>;
    w = load(
      async () => {
        const r = await w.self.fetch!(url, { integrity: await sha256Integrity(good) });
        assert.deepEqual(new Uint8Array(await r.arrayBuffer()), good);
        assert.equal((await w.self.fetch!(missing)).status, 404);
      },
      {
        fetch: async (input) => {
          hits.push(String(input));
          const body = String(input) === url ? served : null;
          served = good;
          return body ? new Response(body) : new Response("x", { status: 404 });
        },
      },
    );
    w.watchPackageDownloads();
    w.prefetchFiles([{ url, file: "q-1.0-py3-none-any.whl" }, { url: missing, file: "gone-1.0-py3-none-any.whl" }]);
    await sleep(5);
    await w.loadPackages(["q"]);
    assert.deepEqual(hits.filter((h) => h === url).length, 2);
    assert.deepEqual(hits.filter((h) => h === missing).length, 2);
    assert.ok(w.posted.some((m) => m.type === "log" && /Prefetched q-1\.0-py3-none-any\.whl does not match its integrity/.test(m.message!)));
  });

  it("the prefetch starts nothing new while a job runs, unless the job asks for it", async () => {
    const files: Record<string, Uint8Array> = {};
    for (let i = 0; i < 7; i++) files[`http://localhost/wheels/r${i}-1.0-py3-none-any.whl`] = bytesOf(10, i);
    const srv = server(files, 20);
    const w = load(async () => {}, { fetch: srv.fetch });
    w.watchPackageDownloads();
    w.jobGate.started(); // a job is in flight
    w.prefetchFiles(Object.keys(files).map((url) => ({ url, file: url.split("/").pop()! })));
    await sleep(5);
    assert.equal(Object.keys(srv.hits).length, 0, "nothing started behind the job");
    // The job asks for the last file: it starts at once.
    const last = Object.keys(files)[6];
    const r = await w.self.fetch!(last);
    assert.equal((await r.arrayBuffer()).byteLength, 10);
    assert.deepEqual(Object.keys(srv.hits), [last]);
    // The job's own stack (a foreground prefetch) goes on while it runs, the rest still waits.
    const mine = Object.keys(files).slice(0, 2);
    w.prefetchFiles(mine.map((url) => ({ url, file: url.split("/").pop()! })), { foreground: true });
    await sleep(60);
    assert.deepEqual(Object.keys(srv.hits).sort(), [last, ...mine].sort());
    w.jobGate.ended();
    await sleep(80);
    for (const url of Object.keys(files)) assert.equal(srv.hits[url], 1, url);
  });

  it("posts Pyodide's per-package lines and errors, inside an install phase named for the packages", async () => {
    const w = load(async (names, opts) => {
      for (const n of names) opts.messageCallback(`Loading ${n}`);
      opts.errorCallback("a warning");
    });
    await w.loadPackages(["pandas", "scipy"]);
    assert.deepEqual(
      w.posted.map((m) => (m.type === "phase" ? ["phase", m.phase?.label ?? null] : [m.type, m.message])),
      [
        ["phase", "Loading pandas, scipy"],
        ["log", "Loading pandas"],
        ["log", "Loading scipy"],
        ["log", "a warning"],
        ["phase", null],
      ],
    );
    assert.equal(w.posted[0].phase?.kind, "install");
  });

  it("posts a line when a long install step finishes", async () => {
    const w = load(async () => {});
    assert.equal(await w.logDone("Installing trimesh", async () => 7), 7);
    const logs = w.posted.filter((m) => m.type === "log");
    assert.equal(logs.length, 1);
    assert.match(logs[0].message!, /^Installing trimesh done in \d+\.\d s$/);
  });

  it("a stack's first imports are an import phase", async () => {
    const w = load(async () => {});
    await w.verifyImports("Verifying SAT stack", "import ada");
    assert.deepEqual(w.posted[0], { type: "log", message: "Verifying SAT stack…" });
    assert.deepEqual(w.posted[1], { type: "phase", phase: { kind: "import", label: "Verifying SAT stack" } });
    assert.deepEqual(w.posted.at(-1), { type: "phase", phase: null });
  });

  it("beats while a phase awaits, with the innermost phase and its age, and stops when the phases close", async () => {
    const w = load(async () => sleep(120), { heartbeatMs: 20 });
    await w.logDone("Loading Pyodide packages for engine-plugin", () => w.loadPackages(["pandas", "scipy"]));
    const beats = w.posted.filter((m) => m.type === "heartbeat");
    assert.ok(beats.length >= 3, `${beats.length} beats`);
    assert.deepEqual(beats[0].phase, { kind: "install", label: "Loading pandas, scipy" });
    assert.ok(beats.every((b, i) => i === 0 || b.elapsedMs! >= beats[i - 1].elapsedMs!));
    const n = w.posted.length;
    await sleep(80);
    assert.equal(w.posted.length, n, "no beat once every phase has closed");
  });

  it("does not beat while the event loop is blocked (a synchronous call, a hang)", async () => {
    const w = load(async () => {}, { heartbeatMs: 20 });
    await w.inPhase("import", "Registering engine-plugin", async () => {
      const until = Date.now() + 300;
      while (Date.now() < until) {
        /* a synchronous Python import holds the worker's thread like this */
      }
    });
    // An overdue tick may slip out as the phase closes; 15 would come from a free loop.
    assert.ok(w.posted.filter((m) => m.type === "heartbeat").length <= 1);
  });

  it("phases that interleave (a prewarm's and a job's) close by identity, not by order", async () => {
    const w = load(async () => {});
    let endA!: () => void;
    const a = w.inPhase("install", "A", () => new Promise<void>((r) => (endA = r)));
    let endB!: () => void;
    const b = w.inPhase("install", "B", () => new Promise<void>((r) => (endB = r)));
    endA();
    await a;
    assert.deepEqual(w.posted.at(-1), { type: "phase", phase: { kind: "install", label: "B" } });
    endB();
    await b;
    assert.deepEqual(w.posted.at(-1), { type: "phase", phase: null });
  });

  // The job gate (#626) holds the background prewarm, not the job; but a job's install can still
  // wait on Pyodide's package lock behind a prewarm's loadPackage already under way. That wait is
  // the prewarm's phase beating, and the watchdog (real timers, scaled down) hears it as life.
  it("a job waiting behind a prewarm's install is kept alive by that install's heartbeat", async () => {
    for (const beating of [true, false]) {
      let lock: Promise<unknown> = Promise.resolve();
      const loadPackage = (names: string[]) => {
        const run = lock.then(() => sleep(names.includes("scipy") ? 400 : 50));
        lock = run;
        return run;
      };
      const expired: string[] = [];
      let watchdog: ReturnType<typeof startJobWatchdog> | null = null;
      const w = load(loadPackage, {
        heartbeatMs: beating ? 25 : 60_000,
        onPost: (m) => watchdog?.hear(m),
      });
      const gate = w.createJobGate();
      const prewarm = w.loadPackages(["pandas", "pytz", "scipy"]); // the prewarm's install, under way
      gate.started(); // a job starts, and is watched from here
      watchdog = startJobWatchdog((m) => expired.push(m), {
        label: "conversion",
        inactivityMs: 150,
        maxMs: 60_000,
        phaseBudgets: { install: { inactivityMs: 150, heartbeatMs: 60_000 } },
      });
      await w.loadPackages(["openpyxl"]); // waits for the lock
      watchdog.clear();
      gate.ended();
      await prewarm;
      if (beating) assert.deepEqual(expired, []);
      else assert.match(expired[0] ?? "", /made no progress for 0s in "Loading/);
    }
  });

  it("loads every package through the logging helper, in a phase", () => {
    assert.equal((src.match(/pyodide\.loadPackage\(/g) || []).length, 1);
    assert.match(
      src,
      /watchPackageDownloads\(\);\s+return inPhase\("install", `Loading \$\{names\.join\(", "\)\}`, \(\) => pyodide\.loadPackage\(names, LOAD_PACKAGE_LOGGING\), \{/,
    );
    assert.match(src, /const LOAD_PACKAGE_LOGGING = \{messageCallback: log, errorCallback: log\};/);
  });

  it("every stack's first imports, the plugin register hook and the core wheel fetches run in a phase", () => {
    for (const s of ["ifc imports", "adapy.cad backend", "SAT stack", "FEM stack", "procedural stack"]) {
      assert.match(src, new RegExp(`await verifyImports\\("Verifying ${s.replace(".", "\\.")}", \``), s);
    }
    assert.doesNotMatch(src, /log\("Verifying/);
    assert.match(src, /await logDone\(`Registering \$\{pluginId\}`, \(\) => pyodide\.runPythonAsync\(`[\s\S]*?`\), "import"\);/);
    assert.match(src, /await inPhase\("install", "Fetching adacpp wasm wheel", \(\) => fetchWheelToFs\(/);
    assert.match(src, /await inPhase\("install", "Fetching adapy \(pyodide\) wheel", \(\) => fetchWheelToFs\(/);
  });
});
