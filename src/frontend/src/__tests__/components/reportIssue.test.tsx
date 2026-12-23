// Help > Report an issue: the minimum-information gate (shared with the server's rule), what the
// viewer captures from its history and console, the form's hints, and the admin deep link a
// tracker issue carries (`/admin#reports?id=<id>`).

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { missingReportFields, REPORT_FIELD_HINT } = await import("@/utils/issueReport/reportGate");
const { trailFromHistory, consoleForReport } = await import("@/utils/issueReport/collectReport");
const { ReportIssueForm } = await import("@/components/ui/ReportIssueDialog");
const { FIELD_CLASS } = await import("@/components/ui/fieldStyle");
const { parseAdminHash, reportsHash, VALID_TABS } = await import("@/components/admin/adminTabs");
const { IssueReportDetail } = await import("@/components/admin/IssueReportsTab");

const full = {
  summary: "Hiding a beam hides the deck",
  whatHappened: "I hid one beam and every object on the deck went.",
  expected: "Only that beam is hidden.",
  steps: "",
  trailSteps: 0,
  hasSequence: false,
};

test("the gate holds a report back until it says what happened, what was expected and how to get there", () => {
  assert.deepEqual(missingReportFields({ ...full, summary: "", whatHappened: "", expected: "" }), ["summary", "what_happened", "expected", "steps"]);
  assert.deepEqual(missingReportFields(full), ["steps"]);
  // Steps may be written, or captured: a trail or a recorded sequence stands in for them.
  assert.deepEqual(missingReportFields({ ...full, steps: "Open the model, hide a beam" }), []);
  assert.deepEqual(missingReportFields({ ...full, trailSteps: 2 }), []);
  assert.deepEqual(missingReportFields({ ...full, hasSequence: true }), []);
  // Whitespace is not information.
  assert.deepEqual(missingReportFields({ ...full, trailSteps: 1, expected: "          " }), ["expected"]);
});

test("the trail is the viewer history's labels: done first, then what could still be redone", () => {
  const trail = trailFromHistory([{ label: "load a.ifc" }, { label: "hide 2 objects" }, { label: " " }], [{ label: "isolate" }, { label: "select 1 object" }]);
  assert.deepEqual(trail.map((s) => `${s.state}:${s.label}`), ["done:load a.ifc", "done:hide 2 objects", "undone:select 1 object", "undone:isolate"]);
});

test("only warnings and errors from the console go with a report, the latest ones", () => {
  const entries = [
    { id: 1, t: 1, level: "log" as const, text: "hello" },
    { id: 2, t: 2, level: "warn" as const, text: "slow" },
    { id: 3, t: 3, level: "error" as const, text: "boom", stack: "at x" },
  ];
  assert.deepEqual(consoleForReport(entries), [
    { level: "warn", message: "slow", at: 2 },
    { level: "error", message: "boom\nat x", at: 3 },
  ]);
  assert.equal(consoleForReport(entries, 1).length, 1);
});

test("the form shows why it is held back only once the user tried to send", () => {
  const props = {
    summary: "",
    whatHappened: "",
    expected: "",
    steps: "",
    onChange: () => {},
    missing: missingReportFields({ ...full, summary: "" }),
    captured: { trail: [], console: [], model: null, sequence: null, screenshot: null },
    includeTrail: true,
    includeScreenshot: true,
    includeSequence: true,
    onToggle: () => {},
  };
  const quiet = renderToStaticMarkup(<ReportIssueForm {...props} touched={false} />);
  assert.ok(!quiet.includes("data-missing"));
  const fields = quiet.match(/<(input|textarea)[^>]*data-field=[^>]*>/g) ?? [];
  assert.equal(fields.length, 4);
  for (const f of fields) assert.ok(f.includes(`class="${FIELD_CLASS}"`), f);
  const loud = renderToStaticMarkup(<ReportIssueForm {...props} touched />);
  assert.ok(loud.includes('data-missing="summary"'));
  assert.ok(loud.includes('data-missing="steps"'));
  assert.ok(loud.includes(REPORT_FIELD_HINT.steps.slice(0, 20)));
  assert.ok(loud.includes("none on the timeline"));
});

test("a tracker issue's link opens the report in Admin > Reports", () => {
  assert.ok(VALID_TABS.has("reports"));
  const id = "11111111-2222-3333-4444-555555555555";
  assert.equal(reportsHash(id), `reports?id=${id}`);
  assert.deepEqual(parseAdminHash(`reports?id=${id}`, new Set()), { tab: "reports", reportId: id });
  assert.deepEqual(parseAdminHash("reports", new Set()), { tab: "reports" });
  // The audit tab's own query is untouched.
  assert.deepEqual(parseAdminHash("audit/log?user_sub=u1", new Set()), { tab: "audit", sub: "log", userSub: "u1" });
});

test("a report's entry offers its attachments, and replays the sequence only where it can", () => {
  const report = {
    id: "11111111-2222-3333-4444-555555555555",
    created_at: "2026-01-01T00:00:00Z",
    user_sub: "u1",
    user_name: "A Person",
    user_email: null,
    summary: "Hiding a beam hides the deck",
    what_happened: "x",
    expected: "y",
    steps: "",
    trail: [{ label: "load a.ifc", state: "done" as const }, { label: "isolate", state: "undone" as const }],
    console_errors: [],
    env: {},
    model: null,
    assets: { "recording.sequence.json": { key: "k", size: 3, name: "repro" } },
    post_status: "posted" as const,
    post_error: null,
    issue_number: 7,
    issue_url: "https://forge.example.com/o/r/issues/7",
  };
  const noop = () => {};
  const html = renderToStaticMarkup(<IssueReportDetail report={report} screenshotUrl={null} onDownload={noop} onReplay={noop} onRepost={noop} />);
  assert.ok(html.includes("Replay the sequence"));
  assert.ok(html.includes("Download sequence"));
  assert.ok(html.includes("(undone)"));
  assert.ok(!html.includes("Post to the tracker"));
  const page = renderToStaticMarkup(<IssueReportDetail report={report} screenshotUrl={null} onDownload={noop} onReplay={null} onRepost={noop} />);
  assert.ok(!page.includes("Replay the sequence"));
  assert.ok(page.includes("open the admin panel from inside the viewer"));
});

test("Admin > Issues lists what the bot held back, and nothing when there is none", async () => {
  const { HeldBackSection } = await import("@/components/admin/AuditIssuesSection");
  const held = [
    { fp: "f1", class: "environment" as const, why: "token:project_locked", count: 3, subjects: ["QQA", "QQB"], last_seen: null, conversion: " → plugin_job", example: "project_locked: QQA: locked" },
  ];
  const html = renderToStaticMarkup(<HeldBackSection held={held} />);
  assert.ok(html.includes("data-held-back") && html.includes("QQA, QQB") && html.includes("3×"));
  assert.equal(renderToStaticMarkup(<HeldBackSection held={[]} />), "");
});
