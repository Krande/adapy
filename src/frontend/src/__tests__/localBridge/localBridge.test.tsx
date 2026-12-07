// The local bridge in the viewer: the "start the bridge" prompt (the exact command for this studio,
// with a copy button), and when "Open in Abaqus CAE..." is enabled.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { LocalBridgePrompt, OpenInCaeButtonView } from "@/components/localBridge/LocalBridge";
import type { BridgeClient } from "@/services/api/localBridge";
import {
  actionEnablement,
  bridgeCommand,
  bridgeState,
  CAE_OPEN_PARTITION,
  caeParams,
  eventLines,
  findAction,
  lastFraction,
  statusText,
  studioUrl,
} from "@/services/localBridge/logic";

function client(actions: string[], host = "pc-1"): BridgeClient {
  return {
    client_id: `c-${host}`,
    connected_at: 1,
    last_seen: 1,
    client: { host, platform: "Windows 11", adapy: "1.0" },
    actions: actions.map((name) => ({ name, title: name, description: "", params_schema: { type: "object" } })),
  };
}

test("studioUrl: the API's origin and path prefix, without /api", () => {
  assert.equal(studioUrl("https://studio.example.com/viewer/?x=1", "/api"), "https://studio.example.com");
  assert.equal(studioUrl("https://studio.example.com/", "https://api.example.com/api"), "https://api.example.com");
  assert.equal(studioUrl("http://localhost:5173/", "/tenant-a/api/"), "http://localhost:5173/tenant-a");
  assert.equal(studioUrl("http://localhost:8000/", ""), "http://localhost:8000");
});

test("the prompt shows the exact command for this studio, a copy button and one line of why", () => {
  const html = renderToStaticMarkup(<LocalBridgePrompt studio="https://studio.example.com" />);
  assert.equal(bridgeCommand("https://studio.example.com"), "ada client start --studio https://studio.example.com");
  assert.match(html, /data-testid="local-bridge-command"[^>]*>ada client start --studio https:\/\/studio.example.com</);
  assert.match(html, />Copy</);
  assert.match(html, /approved in that terminal/);
});

test("bridgeState and actionEnablement", () => {
  assert.equal(bridgeState(null, null), "unknown");
  assert.equal(bridgeState(null, "404"), "unavailable");
  assert.equal(bridgeState([], null), "none");
  assert.equal(bridgeState([client([])], null), "connected");

  assert.deepEqual(actionEnablement([], null, CAE_OPEN_PARTITION), { enabled: false, reason: "No local bridge connected", needsBridge: true });
  const noAction = actionEnablement([client(["other.thing"])], null, CAE_OPEN_PARTITION);
  assert.equal(noAction.enabled, false);
  assert.equal(noAction.needsBridge, false);
  assert.match(noAction.reason!, /does not offer \*\.cae\.open_partition/);
  assert.equal(actionEnablement(null, null, CAE_OPEN_PARTITION).enabled, false);
  assert.equal(actionEnablement(null, "x", CAE_OPEN_PARTITION).needsBridge, false);
  const ok = [client(["other.thing"], "a"), client(["vendor.cae.open_partition"], "b")];
  assert.deepEqual(actionEnablement(ok, null, CAE_OPEN_PARTITION), { enabled: true, reason: null, needsBridge: false });
  assert.equal(actionEnablement(ok, null, CAE_OPEN_PARTITION, "Open a partition run first").enabled, false);
  assert.equal(findAction(ok, CAE_OPEN_PARTITION)!.client.client.host, "b");
});

test("caeParams leaves studio_url to the bridge and an empty folder out", () => {
  assert.deepEqual(caeParams("r1", "input_only", "  "), { run_id: "r1", mode: "input_only" });
  assert.deepEqual(caeParams("r1", "with_partitions", " C:/out "), { run_id: "r1", mode: "with_partitions", output_dir: "C:/out" });
});

test("a request's status and events read as lines", () => {
  const events = [
    { at: 1, status: "awaiting_approval" },
    { at: 2, status: "progress", message: "Downloading", fraction: 0.4 },
    { at: 3, status: "progress", message: "Opening CAE" },
  ];
  assert.deepEqual(eventLines(events), ["Waiting for approval in the terminal", "Downloading", "Opening CAE"]);
  assert.equal(lastFraction(events), 0.4);
  assert.equal(lastFraction([]), null);
  assert.equal(statusText({ status: "rejected", error: "refused on the local computer" }), "Refused on your computer: refused on the local computer");
  assert.equal(statusText({ status: "done", error: null }), "Done");
});

test("Open in Abaqus CAE: enabled only when a connected client advertises the action", () => {
  let state: { clients: BridgeClient[] | null; error: string | null } = { clients: [], error: null };
  const render = (runId: string | null) => renderToStaticMarkup(<OpenInCaeButtonView runId={runId} {...state} />);
  const button = (html: string) => html.match(/<button[^>]*data-testid="open-in-cae"[^>]*>/)![0];

  state = ({ clients: [], error: null });
  let html = render("r1");
  assert.match(button(html), /disabled=""/);
  assert.match(html, /data-testid="open-in-cae-hint"/);

  state = ({ clients: [client(["other.thing"])], error: null });
  html = render("r1");
  assert.match(button(html), /disabled=""/);
  assert.doesNotMatch(html, /open-in-cae-hint/);

  state = ({ clients: [client(["vendor.cae.open_partition"])], error: null });
  assert.doesNotMatch(button(render("r1")), /disabled=""/);
  assert.match(button(render(null)), /disabled=""/);

  state = ({ clients: null, error: "HTTP 404" });
  assert.equal(render("r1"), "");
});
