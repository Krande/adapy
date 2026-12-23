// "Download input as STEP / IFC": the counts, the format, the ignored bodies off by default and
// blocked (with why) when the run has no exact geometry for them, and the export's URL and name.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { DownloadInputPrompt } from "@/components/partition/DownloadInput";
import { adjustmentsText, includeIgnoredBlocked, inputCheckText, inputCounts, inputCountsText, inputExportName, inputExportUrl, partitionedExportBlocked, storedRunId, type FeedRun } from "@/services/partitionFeed";

const run = (files: string[], extra: Partial<FeedRun> = {}): FeedRun => ({ run_id: "r1", finished_at: "2026-01-01T00:00:00Z", files, ...extra });
const noop = () => undefined;
const prompt = (r: FeedRun, format: "step" | "ifc" = "step", includeIgnored = false) =>
  renderToStaticMarkup(
    <DownloadInputPrompt run={r} format={format} includeIgnored={includeIgnored} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );

test("the counts: the partition input and the ignored bodies", () => {
  assert.deepEqual(inputCounts(run([], { bodies: { total: 294, excluded: 242 } })), { plates: 52, ignored: 242 });
  assert.equal(inputCountsText(run([], { bodies: { total: 294, excluded: 242 } })), "52 plates, 242 ignored");
  assert.equal(inputCountsText(run([], { scope: { n_eligible_bodies: 8 } })), "8 plates");
  assert.equal(inputCountsText(run([])), "");
});

test("the export's URL and file name", () => {
  assert.match(inputExportUrl("r 1", "ifc", true), /\/dev\/partition-feed\/runs\/r%201\/export\?format=ifc&ignored=include&geometry=adjusted$/);
  assert.match(inputExportUrl("r1", "step", false, "raw"), /format=step&ignored=exclude&geometry=raw$/);
  assert.equal(inputExportName("r1", "step", false), "r1_input_adjusted.step");
  assert.equal(inputExportName("r1", "ifc", true, "raw"), "r1_input_raw_with_ignored.ifc");
});

test("the prompt: format, counts, ignored bodies off by default and blocked without input_all.step", () => {
  const withAll = run(["input.step", "input_all.step"], { bodies: { total: 294, excluded: 242 } });
  let html = prompt(withAll);
  assert.match(html, /data-testid="download-input-counts"[^>]*>52 plates, 242 ignored</);
  const input = (h: string, id: string) => h.match(new RegExp(`<input[^>]*data-testid="download-input-${id}"[^>]*>`))![0];
  assert.match(input(html, "step"), /checked=""/);
  assert.doesNotMatch(input(html, "ifc"), /checked=""/);
  const box = (h: string) => input(h, "ignored");
  assert.doesNotMatch(box(html), /checked=""|disabled=""/);
  assert.match(html, />r1_input_adjusted\.step</);

  html = prompt(withAll, "ifc", true);
  assert.match(box(html), /checked=""/);
  assert.match(html, />r1_input_adjusted_with_ignored\.ifc</);

  const without = run(["input.step"], { bodies: { total: 294, excluded: 242 } });
  assert.match(includeIgnoredBlocked(without)!, /no exact geometry for its ignored bodies/);
  html = prompt(without, "step", true);
  assert.match(box(html), /disabled=""/);
  assert.doesNotMatch(box(html), /checked=""/);
  assert.match(html, /no input_all\.step/);
  assert.match(html, />r1_input_adjusted\.step</);
});

test("the bodies' health: count, then the faceted / invalid ones by name", () => {
  const check = { bodies: 57, faceted: ["PL_F"], invalid: ["PL_X", "PL_Y"], surfaces: [], short_edges: [], duplicate_faces: [] };
  assert.equal(inputCheckText(check), "57 bodies; 1 faceted (PL_F); 2 invalid (PL_X, PL_Y)");
  assert.equal(inputCheckText({ bodies: 1, faceted: [], invalid: [], surfaces: [] }), "1 body");
  assert.equal(
    inputCheckText({ bodies: 2, faceted: [], invalid: [], surfaces: [], edge_gaps: ["PL_G"], extent_m: 5.17, source: "report" }),
    "2 bodies, 5.2 m across; 1 with edge gaps above tolerance (PL_G) (the run's own check)",
  );
  assert.match(inputCheckText({ bodies: 2, faceted: [], invalid: [], surfaces: [], extent_m: 0.0052 }), /5\.2 mm across/);
  const many = Array.from({ length: 8 }, (_, i) => `B${i}`);
  assert.equal(inputCheckText({ bodies: 8, faceted: many, invalid: [], surfaces: [] }), "8 bodies; 8 faceted (B0, B1, B2, B3, B4, B5, +2)");
  const r = run(["input.step"]);
  const html = renderToStaticMarkup(
    <DownloadInputPrompt run={r} format="step" includeIgnored={false} check={check} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  assert.match(html, /data-testid="download-input-check"[^>]*>57 bodies; 1 faceted \(PL_F\); 2 invalid \(PL_X, PL_Y\)</);
  assert.match(html, /text-amber-300/);
  assert.doesNotMatch(prompt(r), /download-input-check/);
});

test("the geometry: with adjustments by default, raw on request; the adjustments told; ignored bodies as given", () => {
  const withAll = run(["input_regularised.step", "input_all.step"]);
  const check = { bodies: 57, faceted: [], invalid: [], surfaces: [], geometry: "adjusted" as const, adjustments: { count: 89, largest_move_m: 0.0257221 } };
  const radio = (h: string, g: string) => h.match(new RegExp(`<input[^>]*data-testid="download-input-geometry-${g}"[^>]*>`))![0];
  let html = renderToStaticMarkup(
    <DownloadInputPrompt run={withAll} format="step" includeIgnored={false} check={check} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  assert.match(radio(html, "adjusted"), /checked=""/);
  assert.doesNotMatch(radio(html, "raw"), /checked=""/);
  assert.match(html, /data-testid="download-input-adjustments"[^>]*>89 adjustments, largest 25\.7 mm</);
  assert.doesNotMatch(html, /download-input-ignored-raw/);
  html = renderToStaticMarkup(
    <DownloadInputPrompt run={withAll} format="ifc" geometry="raw" includeIgnored check={check} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  assert.match(radio(html, "raw"), /checked=""/);
  assert.doesNotMatch(html, /download-input-adjustments/);
  assert.match(html, />r1_input_raw_with_ignored\.ifc</);
  assert.match(html, /never adjusted: they come as given/);
  assert.equal(adjustmentsText({ adjustments: null }), "");
  assert.equal(adjustmentsText({ adjustments: { count: 0, largest_move_m: 0 } }), "0 adjustments");
  assert.equal(
    adjustmentsText({ adjustments: { count: 197, algorithmic: 185, user: 12, largest_move_m: 0.0257 } }),
    "197 adjustments (185 algorithmic, 12 from your edits), largest 25.7 mm",
  );
  assert.equal(adjustmentsText({ adjustments: { count: 3, algorithmic: 3, user: 0, largest_move_m: 0.001 } }), "3 adjustments, largest 1.0 mm");
  html = renderToStaticMarkup(
    <DownloadInputPrompt run={withAll} format="step" geometry="raw" includeIgnored={false} check={{ error: "no raw input geometry" }} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  assert.match(html, /text-red-300[^>]*>no raw input geometry</);
  assert.match(html, /<button[^>]*disabled=""[^>]*data-testid="download-input-go"/);
});

test("partitioned cellular ACIS (.sat) export option for CAE", () => {
  const withPart = run(["input_regularised.step", "partition.step"]);
  assert.equal(partitionedExportBlocked(withPart), null);
  assert.equal(partitionedExportBlocked(run(["partition.sat"])), null);
  assert.match(partitionedExportBlocked(run(["input.step"]))!, /no partitioned geometry/);

  assert.match(inputExportUrl("r1", "sat", true, "partitioned"), /format=sat&ignored=exclude&geometry=partitioned$/);
  assert.equal(inputExportName("r1", "sat", false, "partitioned"), "r1_partitioned_cells.sat");

  const partCheck = {
    bodies: 256,
    cells: 256,
    shared_internal_faces: 782,
    boundary_faces: 835,
    faceted: [],
    invalid: [],
    surfaces: [],
    extent_m: 5.2,
    geometry: "partitioned" as const,
  };
  assert.equal(inputCheckText(partCheck), "256 cells (782 shared internal faces), 5.2 m across — ACIS cellular topology for CAE");

  const html = renderToStaticMarkup(
    <DownloadInputPrompt run={withPart} format="sat" geometry="partitioned" includeIgnored={false} check={partCheck} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  const input = (h: string, id: string) => h.match(new RegExp(`<input[^>]*data-testid="download-input-${id}"[^>]*>`))![0];
  assert.match(input(html, "geometry-partitioned"), /checked=""/);
  assert.match(input(html, "sat"), /checked=""/);
  assert.match(input(html, "ignored"), /disabled=""/);
  assert.match(html, />r1_partitioned_cells\.sat</);
  assert.match(html, /256 cells \(782 shared internal faces\), 5\.2 m across — ACIS cellular topology for CAE/);

  const noPartHtml = renderToStaticMarkup(
    <DownloadInputPrompt run={run(["input.step"])} format="step" geometry="adjusted" includeIgnored={false} onFormat={noop} onIncludeIgnored={noop} onDownload={noop} onClose={noop} />,
  );
  assert.match(input(noPartHtml, "geometry-partitioned"), /disabled=""/);
  assert.match(input(noPartHtml, "sat"), /disabled=""/);
});

test("a run in a scope's storage downloads from there: a selection opened in FEA Studio", () => {
  assert.equal(storedRunId("_derived/fem_partition/selection-1a/partition.json"), "selection-1a");
  assert.equal(storedRunId("feed:r1"), null);
  assert.equal(storedRunId("mine/a.partition.json"), null);
  assert.equal(storedRunId(null), null);
  assert.match(
    inputExportUrl("selection-1a", "sat", false, "partitioned", "user:me" as never),
    /\/scopes\/user%3Ame\/fem\/partition-runs\/selection-1a\/export\?format=sat&ignored=exclude&geometry=partitioned$/,
  );
});
