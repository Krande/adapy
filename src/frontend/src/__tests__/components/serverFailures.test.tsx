import assert from "node:assert/strict";
import { test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { ServerFailure } from "@/services/api/adminFailures";

const failure = (over: Partial<ServerFailure>): ServerFailure => ({
  fp: "f1",
  kind: "route_error",
  route: "/api/things/{id}",
  method: "GET",
  status: 500,
  exc_type: "KeyError",
  frames: ["ada.x:f"],
  version: "1.2.3",
  count: 12,
  users: 5,
  first_seen: "2030-01-01T00:00:00+00:00",
  last_seen: "2030-01-02T00:00:00+00:00",
  instance: null,
  rss_kb: null,
  in_flight: null,
  issue_number: null,
  issue_url: null,
  no_issue: "no tracker is set up",
  ...over,
});

const render = async (failures: ServerFailure[], audit_unposted = { old: 0, given_up: 0 }) => {
  const { ServerFailuresTable } = await import("@/components/admin/ServerFailuresSection");
  return renderToStaticMarkup(<ServerFailuresTable data={{ failures, audit_unposted }} />);
};

test("a failure is listed with its count, about how many users, and why it has no issue", async () => {
  const html = await render([failure({})]);
  for (const text of ["/api/things/{id}", "KeyError", "(500)", "12×", "about 5", "1.2.3", "no tracker is set up"]) {
    assert.ok(html.includes(text), text);
  }
});

test("a death shows its last memory reading and requests, and links its issue", async () => {
  const html = await render([
    failure({ kind: "server_death", status: null, exc_type: null, users: 0, rss_kb: 2048, in_flight: { "GET /a": 3 }, issue_number: 7, issue_url: "https://tracker.example/7", no_issue: null }),
  ]);
  for (const text of ["Server died", "last memory reading 2 MB", "3× GET /a in progress", 'href="https://tracker.example/7"', "#7"]) {
    assert.ok(html.includes(text), text);
  }
  assert.ok(!html.includes("about 0"));
});

test("audit failures that stay unposted are counted, and an empty list says so", async () => {
  assert.ok(!(await render([])).includes("Not posted"));
  const html = await render([], { old: 3, given_up: 1 });
  assert.ok(html.includes("No failure of the server") && html.includes("4 failed audit rows") && html.includes("3 from before"));
});
