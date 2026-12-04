// A provider's own download formats in the "Download as…" menu (`downloadMenuItems`): offered after
// core's STEP and IFC for ONE selection in a node that provider published, never for a file, a
// group or another provider's node; disabled with the reason when nothing can be exported or no
// worker can write it; and sent through the same route and flow as core's formats.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { TreeNodeData } from "@/components/tree_view/CustomNode";
import {
  downloadMenuItems,
  planSelectionExport,
  providerDownloadBody,
  runExportBody,
  type ProviderDownloadFormat,
  type SelectionExportDeps,
  type SelectionExportPlan,
} from "@/utils/export/selectionExport";
import { buildTreeIndices } from "@/utils/tree_view/treeGraph";

function n(id: string, name: string, children: TreeNodeData[] = [], extra: Partial<TreeNodeData> = {}): TreeNodeData {
  return { id, name, children, ...extra };
}

const PROVIDER = "fixture-source";

function scene() {
  const leaf = n("3", "member-3", [], { model_key: "m2", rangeId: "2" });
  const level = n("2", "level-1", [leaf], { model_key: "m2", rangeId: "1" });
  const assetRoot = n("1", "Area 1", [level], {
    model_key: "m2",
    rangeId: "0",
    source_name: `assets:${PROVIDER}/plant-a/area-1@20260901T100000Z`,
    top_name: "Area 1",
  });
  const fileLeaf = n("12", "bm1", [], { model_key: "m1", rangeId: "1" });
  const fileRoot = n("11", "decks", [fileLeaf], { model_key: "m1", rangeId: "0", source_name: "models/decks.ifc" });
  const idx = buildTreeIndices(n("__roots__", "", [assetRoot, fileRoot]));
  return { idx, assetRoot, level, leaf, fileLeaf };
}

const FORMATS: ProviderDownloadFormat[] = [
  {
    provider: PROVIDER,
    id: "source-db",
    label: "SQLite (source.db)",
    extension: ".source.db",
    media_type: "application/vnd.sqlite3",
    description: "The selection's raw rows",
    job_kind: "asset_download",
    available: true,
  },
  {
    provider: "another-provider",
    id: "other",
    label: "Other (.x)",
    extension: ".x",
    media_type: "application/octet-stream",
    available: true,
  },
];

function plan(row: TreeNodeData): SelectionExportPlan {
  const { idx } = scene();
  return planSelectionExport({ restMode: true, row: idx.byId.get(row.id) ?? row, indices: idx, loadedAssets: [] });
}

test("a node's provider formats follow core's in the menu", () => {
  const { leaf } = scene();
  const items = downloadMenuItems({ plan: plan(leaf), group: false, reason: null, providerFormats: FORMATS });
  assert.deepEqual(
    items.map((i) => [i.label, i.format, i.disabled]),
    [
      ["STEP (.step)", "step", false],
      ["IFC (.ifc)", "ifc", false],
      ["SQLite (source.db)", "source-db", false],
    ],
  );
  const offered = items[2];
  assert.equal(offered.provider?.provider, PROVIDER);
  assert.equal(offered.title, "The selection's raw rows");
});

test("another provider's formats, a file and a group get core's formats only", () => {
  const { fileLeaf, leaf } = scene();
  const formatsOf = (items: ReturnType<typeof downloadMenuItems>) => items.map((i) => i.format);
  // Only another provider offers anything.
  assert.deepEqual(
    formatsOf(downloadMenuItems({ plan: plan(leaf), group: false, reason: null, providerFormats: [FORMATS[1]] })),
    ["step", "ifc"],
  );
  // A file core reads.
  assert.deepEqual(
    formatsOf(downloadMenuItems({ plan: plan(fileLeaf), group: false, reason: null, providerFormats: FORMATS })),
    ["step", "ifc"],
  );
  // Several elements, written as one STEP or IFC.
  assert.deepEqual(
    formatsOf(downloadMenuItems({ plan: plan(leaf), group: true, reason: null, providerFormats: FORMATS })),
    ["step", "ifc"],
  );
  // A server that lists none (or predates the listing).
  assert.deepEqual(
    formatsOf(downloadMenuItems({ plan: plan(leaf), group: false, reason: null, providerFormats: null })),
    ["step", "ifc"],
  );
});

test("a format no worker can write is shown disabled with why, and so is every row when nothing can be exported", () => {
  const { leaf } = scene();
  const down = [{ ...FORMATS[0], available: false }];
  const offline = downloadMenuItems({ plan: plan(leaf), group: false, reason: null, providerFormats: down })[2];
  assert.equal(offline.disabled, true);
  assert.match(offline.title ?? "", /No worker/);

  const blocked = downloadMenuItems({ plan: plan(leaf), group: false, reason: "Select one object", providerFormats: FORMATS });
  assert.ok(blocked.every((i) => i.disabled && i.title === "Select one object"));
});

test("a provider format is asked for through the same route, its id as the format", async () => {
  const { level } = scene();
  const p = plan(level);
  assert.ok(p.ok);
  const body = providerDownloadBody(p.request, "source-db");
  assert.deepEqual(body, {
    provider: PROVIDER,
    collection: "plant-a",
    subject: "area-1",
    revision: "20260901T100000Z",
    node: "area-1",
    format: "source-db",
    element: "level-1",
    path: ["level-1"],
    label: "Area 1",
  });

  const sent: Record<string, unknown>[] = [];
  const downloaded: string[] = [];
  const deps: SelectionExportDeps = {
    api: {
      async exportSelection(_scope, b) {
        sent.push(b);
        return { job_id: "j1", derived_key: "_derived/export/t/k/level-1.source.db", cached: false, filename: "level-1.source.db" };
      },
      async jobStatus() {
        return { status: "done", error: null };
      },
    },
    download: async (_scope, key, filename) => void downloaded.push(`${key}|${filename}`),
    wait: async () => {},
  };
  const out = await runExportBody(deps, "user:me", body);
  assert.equal(sent[0].format, "source-db");
  assert.deepEqual(downloaded, ["_derived/export/t/k/level-1.source.db|level-1.source.db"]);
  assert.equal(out.filename, "level-1.source.db");
});
