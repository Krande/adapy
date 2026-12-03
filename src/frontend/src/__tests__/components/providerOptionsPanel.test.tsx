// The provider options panel: what it shows for each state of a choices job, the context a
// provider gives with its list, and the "Survey again" action.
import { strict as assert } from "node:assert";
import { test } from "node:test";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { ChoicesJobs, ChoicesRun } from "@/assets/choicesJobs";
import type { CollectionRequestDeps } from "@/assets/collectionRequest";
import type { ListedChoices } from "@/assets/providerOptions";
import { ProviderSection } from "@/components/asset_browser/ProviderOptionsPanel";
import { DEFAULT_CHOICES_REFRESH, type AssetRequestOptions } from "@/services/assetScopeCollections";

const DECLARED: AssetRequestOptions = {
  pluginId: "exporter",
  decls: [{ name: "dbs", type: "string_list", title: "Extra databases" }],
  choices: { pluginId: "exporter", options: { action: "list" }, collectionOption: "project", label: "List them", requiresAdmin: true },
  refresh: DEFAULT_CHOICES_REFRESH,
};

const JOB = { jobId: "j-42", derivedKey: "k", scope: "providers", refresh: false, startedAt: "2026-12-01T00:00:00Z" };

function jobsShowing(run: ChoicesRun | undefined): ChoicesJobs {
  return {
    get: () => run,
    subscribe: () => () => undefined,
    start: async () => run!,
    resume: async () => run,
  };
}

function render(opts: { run?: ChoicesRun; cached?: ListedChoices | null; declared?: AssetRequestOptions } = {}) {
  return renderToStaticMarkup(
    <ProviderSection
      scope="s"
      collection="alpha"
      providerId="vendor"
      declared={opts.declared ?? DECLARED}
      stored={{}}
      cached={opts.cached ?? null}
      deps={() => ({}) as CollectionRequestDeps}
      onSaved={() => undefined}
      jobs={jobsShowing(opts.run)}
    />,
  );
}

const CACHED: ListedChoices = {
  listed_at: "2026-12-01T10:00:00Z",
  options: { dbs: [{ value: "A", label: "A", description: "the A database" }, { value: "B", label: "B", unread: "locked" }] },
  warnings: ["one database could not be read"],
  survey: { surveyed: true, at: "2026-12-01T09:00:00Z", fresh: true },
};

test("a failed listing shows the job's status, error and warnings, and keeps the saved list", () => {
  const html = render({
    cached: CACHED,
    run: { phase: "failed", job: JOB, message: "The choices job error: source unreachable. The saved listing was kept.", warnings: ["survey aborted"] },
  });
  assert.match(html, /Could not list the choices: The choices job error: source unreachable/);
  assert.match(html, /survey aborted/);
  // The previous listing is still on screen.
  assert.match(html, /the A database/);
});

test("a listing shows the provider's warnings and when its sites were surveyed", () => {
  const html = render({ cached: CACHED });
  assert.match(html, /one database could not be read/);
  assert.match(html, /Sites surveyed at /);
  // A choice's own unread reason, when the description does not already carry it.
  assert.match(html, /Could not be read: locked/);
});

test("an unsurveyed or stale inventory says so", () => {
  assert.match(render({ cached: { ...CACHED, survey: { surveyed: false } } }), /Sites not surveyed yet/);
  assert.match(render({ cached: { ...CACHED, survey: { surveyed: true, at: "2026-12-01T09:00:00Z", fresh: false } } }), /may be out of date/);
});

test("Survey again is offered with a note that it can take minutes; a provider's own label wins", () => {
  const html = render();
  assert.match(html, />Survey again</);
  assert.match(html, /can take minutes/);
  const own = render({ declared: { ...DECLARED, refresh: { label: "Rescan project", description: "Reads every site.", options: { full: true } } } });
  assert.match(own, />Rescan project</);
  assert.match(own, /Reads every site\./);
});

test("no choices job declared, no listing or survey buttons", () => {
  const html = render({ declared: { ...DECLARED, choices: null, refresh: null } });
  assert.doesNotMatch(html, /Survey again/);
  assert.doesNotMatch(html, /List choices/);
});

test("while a job runs, both buttons wait and the panel says the job outlives it", () => {
  const html = render({ run: { phase: "running", job: JOB, stage: "surveying sites" } });
  assert.match(html, /Listing…/);
  assert.match(html, /surveying sites/);
  assert.match(html, /keeps running if this panel is closed/);
  assert.match(html, /<button[^>]*disabled=""[^>]*>Survey again</);
});

test("a wait that gave up says the job is still running and offers Check again", () => {
  const html = render({ run: { phase: "stalled", job: JOB, status: "running", message: "The choices job (j-42) is still running." } });
  assert.match(html, /still running/);
  assert.match(html, />Check again</);
});
