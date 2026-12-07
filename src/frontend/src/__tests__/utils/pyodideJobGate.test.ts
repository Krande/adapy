// Jobs first, background installs after (pyodide_worker.js createJobGate, prewarmPlugins,
// ensurePluginWheel), and what a prewarm readies by default -- run from the worker's own source.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

const WORKER = path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js");
const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");

function declaration(head: string): string {
  const start = src.indexOf(head);
  assert.ok(start >= 0, head);
  const end = head.startsWith("const ") ? src.indexOf(";\n", start) + 2 : src.indexOf("\n}\n", start) + 3;
  return src.slice(start, end);
}

type Gate = {
  started(): void;
  ended(): void;
  claim(id: string): void;
  active(): number;
  wait(id?: string): Promise<void>;
};
const createJobGate = new Function(`${declaration("function createJobGate(")}\nreturn createJobGate;`)() as () => Gate;

const tick = () => new Promise((r) => setTimeout(r, 0));

describe("the job gate", () => {
  it("lets a background install through when no job runs", async () => {
    const gate = createJobGate();
    await gate.wait("plugin-a");
    assert.equal(gate.active(), 0);
  });

  it("holds a background install while a job runs, and lets it go when the job ends", async () => {
    const gate = createJobGate();
    gate.started();
    let through = false;
    const waiting = gate.wait("plugin-a").then(() => (through = true));
    await tick();
    assert.equal(through, false);
    gate.started(); // a second job
    gate.ended();
    await tick();
    assert.equal(through, false, "one job still runs");
    gate.ended();
    await waiting;
    assert.equal(through, true);
  });

  it("lets the install of a plugin a job asked for go on (the job waits for it)", async () => {
    const gate = createJobGate();
    gate.started();
    let a = false;
    let b = false;
    const wa = gate.wait("plugin-a").then(() => (a = true));
    void gate.wait("plugin-b").then(() => (b = true));
    gate.claim("plugin-a");
    await wa;
    await tick();
    assert.equal(a, true);
    assert.equal(b, false, "another plugin still waits");
    gate.ended();
    await tick();
    assert.equal(b, true);
  });
});

describe("the worker uses it", () => {
  it("counts every job message while it runs", () => {
    for (const t of ["convert", "run-plugin-job", "run-core-job", "procedural-compile", "run-procedural-engine", "run-procedural-io"]) {
      assert.ok(declaration("const JOB_MESSAGE_TYPES").includes(`"${t}"`), t);
    }
    const onmessage = src.slice(src.indexOf("self.onmessage = (e) => {"), src.indexOf("async function handleMessage("));
    assert.match(onmessage, /if \(isJob\) \{\s*jobGate\.started\(\);/);
    assert.match(onmessage, /jobGate\.ended\(\)/);
  });

  it("the plugin prewarm starts no plugin, and no step of one, while a job runs", () => {
    const prewarm = declaration("async function prewarmPlugins(");
    assert.match(prewarm, /await jobGate\.wait\(plan\.id\);\s*await ensurePluginWheel\(plan, \{background: true\}\);/);
    const install = declaration("function ensurePluginWheel(");
    assert.match(install, /if \(!background\) jobGate\.claim\(pluginId\);/);
    assert.ok((install.match(/await turn\(\);/g) ?? []).length >= 4, "a turn before each step");
  });

  it("a prewarm readies the stacks its message names (the page picks them), else the CAD and FEA stacks", () => {
    assert.match(declaration("const DEFAULT_PREWARM_STACKS"), /\["sat", "fem"\]/);
    const stacks = src.slice(src.indexOf("const PREWARM_STACKS = {"), src.indexOf("async function prewarmStacks("));
    assert.match(stacks, /fem: async \(\) => \{\s*await ensureFemStack\(\);/);
    assert.match(stacks, /procedural: \(\) => ensureProceduralStack\(\),/);
    assert.match(src, /const stacks = Array\.isArray\(data\.stacks\) \? data\.stacks : DEFAULT_PREWARM_STACKS;/);
    assert.match(src, /await prewarmStacks\(stacks\);/);
  });

  it("between its stacks the prewarm waits for a running job, and prewarm messages run one after another", () => {
    assert.match(declaration("async function prewarmStacks("), /await jobGate\.wait\(\);\s*prewarmStack = name;/);
    assert.match(src, /prewarmChain = prewarmChain\.then\(run, run\);/);
  });
});
