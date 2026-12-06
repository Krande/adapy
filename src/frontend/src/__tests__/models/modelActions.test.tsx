// Model actions (plugin API 1.46.0): a backend plugin's button on the selected model, enabled or
// disabled with the plugin's reason, and the generic `ada.report@1` it answers. Synthetic plugin.
import assert from "node:assert/strict";
import { test } from "node:test";

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { ModelActionButtons } = await import("@/components/models/ModelActionButtons");
const R = await import("@/utils/reports/adaReport");
const { PLUGIN_API_VERSION } = await import("@/plugins/registry");

type Action = import("@/services/api/modelActions").ModelActionState;

const action = (over: Partial<Action> = {}): Action => ({
  plugin_id: "demo-checker",
  id: "check",
  label: "Check",
  title: "Check the model",
  enabled: true,
  reason: null,
  options: { action: "check", model_ref: "procedural/u1" },
  result: "report",
  reports: [],
  ...over,
});

const html = (actions: Action[], busy: string | null = null) =>
  renderToStaticMarkup(
    React.createElement(ModelActionButtons, { actions, busy, onRun: () => {}, onOpenReport: () => {} }),
  );

test("the plugin API version carries model actions", () => {
  const [major, minor] = PLUGIN_API_VERSION.split(".").map(Number);
  assert.ok(major > 1 || (major === 1 && minor >= 46));
});

test("an enabled action is a clickable button titled with what it does", () => {
  const out = html([action()]);
  assert.match(out, /data-model-action="check"/);
  assert.match(out, /data-enabled="true"/);
  assert.doesNotMatch(out, /disabled=""/);
  assert.match(out, /title="Check the model"/);
  assert.doesNotMatch(out, /data-model-action-reason/);
});

test("a disabled action shows the plugin's reason, beside it and as its tooltip", () => {
  const reason = "nothing uploaded yet ??? upload one first";
  const out = html([action({ enabled: false, reason })]);
  assert.match(out, /disabled=""/);
  assert.match(out, /data-enabled="false"/);
  assert.ok(out.includes(`title="${reason}"`));
  assert.ok(out.includes(`data-model-action-reason="check">${reason}<`));
});

test("a running action disables every button; earlier results are one click away", () => {
  const out = html([action({ reports: ["_derived/demo-checker/r/2.json"] }), action({ id: "other", label: "Other" })], "check");
  assert.equal((out.match(/disabled=""/g) ?? []).length, 2);
  assert.match(out, /Check\.\.\./);
  assert.match(out, /data-model-action-last="check"/);
});

const report: import("@/utils/reports/adaReport").AdaReport = {
  schema: "ada.report@1",
  title: "Check",
  status: "error",
  statuses: { ok: { severity: "ok" }, swapped: { severity: "info" }, off: { severity: "error" }, extra: { severity: "warning" } },
  sections: [
    {
      id: "s",
      title: "/SITE",
      findings: [
        { id: "1", status: "swapped", label: "b2", select: ["b2"] },
        { id: "2", status: "off", label: "b1", select: ["/f/b1", "b1"] },
        { id: "3", status: "extra", label: "x9", select: [] },
        { id: "4", status: "extra", label: "p3", select: ["p3"] },
      ],
    },
  ],
};

test("a report's statuses grade its findings; unknown ones read as themselves or info", () => {
  assert.equal(R.severityOf(report, "off"), "error");
  assert.equal(R.severityOf(report, "swapped"), "info");
  assert.equal(R.severityOf(null, "warning"), "warning");
  assert.equal(R.severityOf(report, "mystery"), "info");
  assert.ok(R.isAdaReport(report));
  assert.ok(!R.isAdaReport({ schema: "other" }));
});

test("errors and warnings are coloured, by every name they may go by; the worst are listed first", () => {
  const colours = R.namesToColour(report);
  assert.deepEqual(colours.get(R.SEVERITY_COLOR.error), ["/f/b1", "b1"]);
  assert.deepEqual(colours.get(R.SEVERITY_COLOR.warning), ["p3"]);
  assert.equal(colours.get(R.SEVERITY_COLOR.info), undefined);
  assert.deepEqual(R.rankedFindings(report, report.sections[0]).map((f) => f.id), ["2", "3", "4", "1"]);
});

test("the selected model is the edited procedural model, else a loaded file", () => {
  assert.equal(R.modelRefOf("u1", "models/a.ifc"), "procedural/u1");
  assert.equal(R.modelRefOf(null, "models/a.ifc"), "file/models/a.ifc");
  assert.equal(R.modelRefOf(null, "procedural:demo/Mini"), null);
  assert.equal(R.modelRefOf(null, null), null);
});
