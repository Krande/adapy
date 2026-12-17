// The builder compiles in the browser by default; committing stores the model.
//
// A real build needs Pyodide, which `node --test` does not run, so this pins the routing at the
// source (as replaceSource.test.ts does for the loaders):
//  - Compile (committed) and Compile preview build in the browser first (creating a model from
//    a template builds nothing until asked), and reach the server worker only when the execution policy's "procedural_compile"
//    order says so (worker first, or after a failed browser build) or when the build has no
//    browser path (services/compute/proceduralBrowserEngine, tested on its own);
//  - the browser build asks the server to build nothing; it stores its GLB as the model's
//    one stored compile in the background, after it is shown (compiledUpload.test.ts);
//  - commit still saves the document on the server (commitModel), not a worker job.
import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const read = (rel: string): string => readFileSync(new URL(`../../${rel}`, import.meta.url), "utf8");

const jobs = read("state/cellbuilder/jobsSlice.ts");

function body(name: string): string {
  const start = jobs.indexOf(`    ${name}: async (`);
  assert.ok(start >= 0, `${name} not found`);
  const next = jobs.indexOf("\n    }", start);
  return jobs.slice(start, next);
}

test("compile and compile preview route through the execution policy before the worker", () => {
  for (const name of ["compile", "compilePreview"]) {
    const b = body(name);
    const routeAt = b.indexOf("await routeBuild(lod, ");
    const serverAt = b.indexOf("startCompileJob(");
    assert.ok(routeAt >= 0 && serverAt > routeAt, `${name}: routed first, worker after`);
    assert.match(b, /if \(route === "done" \|\| route === null\) return;/);
    assert.match(b, /runOnWorker: route\.runOnWorker/);
  }
});

test("the policy order decides; server-only builds stay unjudged worker jobs", () => {
  const start = jobs.indexOf("const routeBuild = async");
  assert.ok(start >= 0);
  // Bounded by the slice's own returned object literal (`return {\n    autoCompile:`), not a
  // bare "  return {": routeBuild's body now has an indented `return {...}` of its own (the
  // worker branch, logged before it returns), which a plain "  return {" search would stop at.
  const b = jobs.slice(start, jobs.indexOf("  return {\n    autoCompile:", start));
  // The detail LOD asks browserEngineRoute first; with no browser path it is an unjudged worker job.
  assert.match(
    b,
    /if \(lod === "detail"\) \{[\s\S]*?browserEngineRoute\(\{[\s\S]*?lod,[\s\S]*?if \(route\.kind === "server-only"\) return \{ runOnWorker: false, pyodideFallback: false \};/,
  );
  assert.ok(b.indexOf("browserEngineRoute(") < b.indexOf("refreshAccessIfStale()"), "detail is judged before the policy");
  assert.match(b, /planExecution\("procedural_compile", get\(\)\.selectedEngine \|\| "\*"/);
  // A LOCAL deployment's worker is only this process's own Python: before trying it, check it
  // actually registered the selected engine itself (localWorkerSupportsEngine), else skip to
  // the next engine in the order (Pyodide) instead of dispatching to a worker that cannot do it.
  assert.match(
    b,
    /if \(localJobs && !localWorkerSupportsEngine\(get\(\)\.selectedEngine, get\(\)\.engines\)\) \{[\s\S]*?continue;/,
  );
  // A compile that goes to the worker logs the engine it ran on (named "Local Python" for a
  // LOCAL deployment, "Server worker" otherwise -- executionPolicyModel.ts's engineLabel).
  assert.match(
    b,
    /if \(engine === "worker"\) \{[\s\S]*?console\.info\([\s\S]*?engineLabel\("worker", \{ localJobs \}\)[\s\S]*?return \{ runOnWorker: plan\.browserPath, pyodideFallback \};/,
  );
  assert.match(b, /await runBrowserCompile\(label, lod\)/);
  assert.match(b, /if \(outcome === "server-only"\) return \{ runOnWorker: false, pyodideFallback: false \};/);
});

test("a failed LOCAL worker build retries once on Pyodide before the error is shown", () => {
  const start = jobs.indexOf("const retryOnPyodideAfterLocalWorkerFailure = async");
  assert.ok(start >= 0);
  const end = jobs.indexOf("\n  return {\n    autoCompile:", start);
  const b = jobs.slice(start, end);
  // Never for a cloud deployment, and never without a Pyodide leg actually in the order.
  assert.match(b, /if \(!route\.runOnWorker \|\| !route\.pyodideFallback \|\| !runtime\.localJobs\(\)\) return;/);
  // Only a build that actually ended in error is worth retrying.
  assert.match(b, /if \(!failed \|\| failed\.status !== "error"\) return;/);
  assert.match(b, /const outcome = await runBrowserCompile\(label, lod\);/);
  // A "server-only" retry outcome clears `compileJob` (toServer()) without an error of its
  // own: put the worker's original failure back rather than leave the build looking like it
  // never ran. A real browser failure ("error") is left as the (fresher) answer instead.
  assert.match(b, /if \(outcome === "server-only"\) set\(\{ compileJob: failed \}\);/);
  assert.ok(!/if \(outcome === "error"\) set\(\{ compileJob: failed \}\)/.test(b));
  // Both compile() and compilePreview() call it after starting the (possibly worker) job.
  for (const name of ["compile", "compilePreview"]) {
    const bodyText = body(name);
    assert.match(bodyText, /await retryOnPyodideAfterLocalWorkerFailure\(lod, browserLabel\(active\.name, lod\), route\);/);
  }
});

test("the browser build is shown first and stored on the server in the background", () => {
  const start = jobs.indexOf("const runBrowserCompile = async");
  const end = jobs.indexOf("const routeBuild", start);
  const b = jobs.slice(start, end);
  assert.ok(start >= 0 && end > start);
  // The ticket is asked for when the build starts (the server orders compiles by it), only
  // where the transport has a server store, and its failure never fails the build.
  assert.match(b, /supports\("storeCompiled"\)[\s\S]*?compiledTicket\([\s\S]*?\.catch\(\(\) => null\)/);
  assert.ok(b.indexOf("compiledTicket(") < b.indexOf("compileProceduralViaPyodide("), "ticket before the build");
  // The upload starts after the model is shown and is never awaited by the build.
  const shownAt = b.indexOf("load_glb_from_bytes(");
  const uploadAt = b.indexOf("scheduleCompiledUpload(");
  assert.ok(shownAt >= 0 && uploadAt > shownAt, "uploaded after it is shown");
  assert.match(b, /void import\("@\/services\/conversion\/compiledUpload"\)/);
  assert.ok(!/await [^;]*scheduleCompiledUpload/.test(b), "the view never waits on the upload");
  // Once stored, the result carries the stored key, as a server build's does.
  assert.match(b, /compileJob: \{ \.\.\.shown, derivedKey: stored\.key \}/);
  // ... and so does the result on screen, for a sequence that shows it again (builderChannels.ts).
  assert.match(b, /resultKey: stored\.key/);
  assert.match(b, /compileProceduralViaPyodide\(/);
  // An engine a baked plugin wheel registers runs through that plugin's install plan.
  assert.match(b, /route\.kind === "baked"[\s\S]*?runProceduralEngineViaPyodide\(route\.engine, doc, \{ onLog, lod, signal \}\)/);
  // Kill on its toast row stops it, and a killed build is not handed to the next engine.
  assert.match(b, /registerBrowserJob\(\{ storeKey: proceduralToastKey\(label\) \}\)/);
  assert.match(jobs, /if \(outcome === "cancelled"\) return null;/);
  assert.match(b, /load_glb_from_bytes\(bytes, sourceName, false, "replaceSource"\)/);
  // Each LOD loads under its own source, as the server results do (viewResult).
  assert.match(b, /lod === "detail" \? `procedural-detail:\$\{active\.name\}` : `procedural:\$\{active\.name\}`/);
  // The build itself never asks the server to build it, nor writes anywhere but the stored compile.
  for (const server of ["previewModel", "compileModel", "putBlob", "uploadDerived", "fetch("]) {
    assert.ok(!b.includes(server), `the browser build must not reach the server (${server})`);
  }
});

test("handing a build to the server removes the browser's toast", () => {
  // Every "server-only" return goes through toServer(), which clears the toast the
  // browser attempt put up; left "running", it never finishes and the build looks stuck.
  const start = jobs.indexOf("const runBrowserCompile = async");
  const end = jobs.indexOf("const routeBuild", start);
  const b = jobs.slice(start, end);
  assert.match(b, /const toServer = \(\): "server-only" => \{[\s\S]*?clearJob\(proceduralToastKey\(label\)\)/);
  const bare = b.replace(/const toServer = [\s\S]*?\n {4}\};/, "").match(/return "server-only"/g) ?? [];
  assert.equal(bare.length, 0, "a server-only return bypasses toServer()");
  // An engine with no browser path (browserEngineRoute: a worker-advertised engine no baked
  // wheel registers, a detail build) is handed over without asking the server to resolve it.
  assert.match(b, /if \(route\.kind === "server-only"\) return toServer\(\);/);
  assert.ok(
    b.indexOf('route.kind === "server-only"') < b.indexOf("resolveEngine("),
    "server-only is decided before the resolve call",
  );
});

test("creating a model from a template opens it and starts no build", () => {
  // A build the user did not ask for lands whenever it finishes (a first browser build installs
  // the engine first), in the middle of whatever the user does with the model by then, and it
  // stores nothing. The model builds when asked: Compile, or opening a result view.
  const src = read("components/storage/browser/useProceduralModels.ts");
  const start = src.indexOf("const createProceduralModelFromTemplate = async");
  assert.ok(start >= 0);
  const b = src.slice(start, src.indexOf("\n    };", start));
  // Created for the template's own engine (not the deployment's default), its doc naming it.
  assert.match(b, /createProceduralModel\(scopeKey, name\.trim\(\), \{engine: tpl\.engine\}\)/);
  assert.match(b, /const doc = tpl\.doc\.engine \? tpl\.doc : \{\.\.\.tpl\.doc, engine: tpl\.engine\}/);
  assert.match(b, /commitProceduralModel\(scopeKey, detail\.id, doc, detail\.revision\)/);
  assert.match(b, /\.open\(fresh\.id, fresh\.name, revision, fresh\.doc\)/);
  for (const build of ["compileProceduralModel(", "previewProceduralModel(", ".compile(", ".compilePreview(", "compileInBrowser("]) {
    assert.ok(!b.includes(build), `template create must not start a build (${build})`);
  }
});

test("committing stores the model on the server", () => {
  const doc = read("state/cellbuilder/documentSlice.ts");
  const commit = doc.slice(doc.indexOf("commit: async () => {"));
  assert.match(commit, /capabilities\.procedural\.commitModel\(/);
});
