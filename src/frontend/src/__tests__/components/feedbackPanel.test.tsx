// The Feedback panel: the per-category gate, the recorded trace (camera moves kept only when the
// camera moved, everything scrubbed), the attachment limits, the privacy note that follows the
// server's answer, the log's status chips, the admin switch, and the dialog / status-bar wiring.

import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const model = await import("@/utils/feedback/feedbackModel");
const { TraceBuilder, cameraMoved, traceSummary, TRACE_FORMAT } = await import("@/utils/feedback/traceBuilder");
const { default: FeedbackPanel, FeedbackForm, FeedbackLogList, FeedbackPrivacyNote } = await import("@/components/feedback/FeedbackPanel");
const { FIELD_CLASS } = await import("@/components/ui/fieldStyle");
const { FeedbackSwitchView } = await import("@/components/admin/FeedbackSwitchSection");
const { elapsedLabel } = await import("@/components/feedback/RecordingIndicator");
const { CORE_STATUS_ITEM_IDS } = await import("@/layout/statusItems");
const { useFeedbackConfig, useFeedbackDraft, feedbackOffered } = await import("@/utils/feedback/draftStore");
const { recordingState, setRecordingState } = await import("@/utils/feedback/recordingState");

const draft = { category: "bug" as const, summary: "", notes: "", expected: "", steps: "", trailSteps: 0, hasRecording: false };

test("a bug keeps the report's gate; other categories need a title and notes", () => {
  assert.deepEqual(model.missingFeedbackFields(draft), ["summary", "what_happened", "expected", "steps"]);
  const bug = { ...draft, summary: "Hull has a hole", notes: "A triangle fan is missing at frame 12.", expected: "Closed hull" };
  assert.deepEqual(model.missingFeedbackFields(bug), ["steps"]);
  // A recording stands in for written steps.
  assert.deepEqual(model.missingFeedbackFields({ ...bug, hasRecording: true }), []);
  assert.deepEqual(model.missingFeedbackFields({ ...draft, category: "feature", summary: "Snap to edges", notes: "short" }), ["what_happened"]);
  assert.deepEqual(model.missingFeedbackFields({ ...draft, category: "docs", summary: "Export page", notes: "The wording is unclear." }), []);
  assert.deepEqual(model.CATEGORIES.map((c) => c.id), ["bug", "feature", "question", "performance", "docs"]);
});

test("console lines are scrubbed before they leave the browser", () => {
  const out = model.scrubText(
    "GET https://u:pw@store.example.com/b/x.ifc?X-Amz-Signature=dead&X-Amz-Credential=AK failed; Authorization: Bearer abcdefghijkl; api_key=zzz",
  );
  for (const secret of ["dead", "Credential=AK", "abcdefghijkl", "zzz", "pw@"]) assert.ok(!out.includes(secret), secret);
  assert.ok(out.includes("store.example.com/b/x.ifc?<redacted>"));
  assert.equal(model.scrubText("x".repeat(5000)).length, 2000);
});

test("attachment limits", () => {
  assert.equal(model.imageProblem({ type: "image/svg+xml", size: 10 }, 0), "Attach a PNG, JPEG or WebP image.");
  assert.match(model.imageProblem({ type: "image/png", size: 9 * 1024 * 1024 }, 0) ?? "", /at most 8 MB/);
  assert.match(model.imageProblem({ type: "image/png", size: 10 }, 4) ?? "", /At most 4 images/);
  assert.equal(model.imageProblem({ type: "image/webp", size: 10 }, 1), null);
  assert.equal(model.attachmentsProblem({ images: [10], trace: 10, video: 10 }), null);
  assert.match(model.attachmentsProblem({ images: [], trace: 0, video: 21 * 1024 * 1024 }) ?? "", /screen recording/);
  assert.equal(model.base64Bytes("data:image/png;base64,AAAA"), 3);
  assert.equal(model.base64Bytes("AA=="), 1);
});

test("the trace notes actions, camera moves only when the camera moved, and scrubs", () => {
  let now = 1000;
  const b = new TraceBuilder(() => now, 6);
  b.camera({ position: [10, 0, 0], target: [0, 0, 0] });
  now += 100;
  b.camera({ position: [10.000001, 0, 0], target: [0, 0, 0] }); // not a move
  b.camera({ position: [5, 5, 0], target: [0, 0, 0] });
  b.action("hide 2 objects");
  b.action("   ");
  b.selection(2);
  b.selection(2);
  b.console("error", "fetch https://s.example.com/a?sig=secret failed");
  b.model(["models/a.ifc"]);
  b.note("one too many"); // over the cap
  const doc = b.finish({ scene: { scope: "project:p" }, env: { adapy_version: "1" }, device: {} });
  assert.equal(doc.format, TRACE_FORMAT);
  assert.equal(doc.truncated, true);
  assert.deepEqual(doc.events.map((e) => e.kind), ["camera", "camera", "action", "selection", "console", "model"]);
  assert.equal(doc.events[1].t, 100);
  assert.ok(!JSON.stringify(doc).includes("secret"));
  assert.match(traceSummary(doc), /1 action, 2 camera moves, 1 warning\/error/);
  assert.equal(cameraMoved(null, { position: [0, 0, 1], target: [0, 0, 0] }), true);
});

const config = { enabled: true, notes_to_tracker: false };
const formProps = {
  config,
  draft: { category: "bug" as const, summary: "", notes: "", expected: "", steps: "", includeTrail: true },
  images: [],
  traceLine: null,
  hasVideo: false,
  recordingNote: null,
  trailSteps: 3,
  missing: model.missingFeedbackFields(draft),
  touched: false,
  problem: null,
  withScreen: false,
  onChange: () => {},
  onAddFiles: () => {},
  onCapture: () => {},
  onRemoveImage: () => {},
  onRecord: () => {},
  onDropRecording: () => {},
  onWithScreen: () => {},
};

test("the form: attachments and Record for a bug only, hints once the user tried to send", () => {
  const bug = renderToStaticMarkup(<FeedbackForm {...formProps} />);
  assert.ok(bug.includes("data-feedback-attachments") && bug.includes("data-feedback-record"));
  assert.ok(!bug.includes("data-missing"));
  const loud = renderToStaticMarkup(<FeedbackForm {...formProps} touched />);
  assert.ok(loud.includes('data-missing="summary"') && loud.includes('data-missing="steps"'));
  const feature = renderToStaticMarkup(<FeedbackForm {...formProps} draft={{ ...formProps.draft, category: "feature" }} />);
  assert.ok(!feature.includes("data-feedback-attachments") && !feature.includes('data-field="expected"'));
  const recorded = renderToStaticMarkup(<FeedbackForm {...formProps} traceLine="4.2 s: 1 action" hasVideo />);
  assert.ok(recorded.includes("Recorded: 4.2 s: 1 action") && recorded.includes("+ screen video") && recorded.includes("Record again"));
});

const text = (html: string) => html.replace(/<[^>]*>/g, "").replace(/&#x27;/g, "'");

test("the privacy note follows the server's setting, word for word", () => {
  const kept = "Images, recordings, console lines and the open models stay on this server, visible to you and its administrators.";
  assert.equal(
    text(renderToStaticMarkup(<FeedbackPrivacyNote notesToTracker />)),
    `Your title and notes go to the issue tracker, where the maintainers see them. Don't write secrets, customer or project names you would not put there. ${kept}`,
  );
  assert.equal(
    text(renderToStaticMarkup(<FeedbackPrivacyNote notesToTracker={false} />)),
    `Your title goes to the issue tracker, where the maintainers see it; your notes stay on this server. Keep secrets and customer or project names out of the title. ${kept}`,
  );
});

test("every text field and list of the form carries the shared field style", () => {
  const html = renderToStaticMarkup(<FeedbackForm {...formProps} />);
  const fields = html.match(/<(input|textarea|select)[^>]*data-field=[^>]*>/g) ?? [];
  assert.equal(fields.length, 5);
  for (const f of fields) assert.ok(f.includes(`class="${FIELD_CLASS}"`), f);
});

test("the panel has one scroll area; the tabs and the privacy note are outside it, the note above the buttons", () => {
  const before = useFeedbackConfig.getState().config;
  setServerState(useFeedbackConfig, { config });
  try {
    for (const tab of ["send", "log"] as const) {
      const html = renderToStaticMarkup(<FeedbackPanel onClose={() => {}} tab={tab} />);
      assert.equal(html.match(/overflow(-y)?-(auto|scroll)/g)?.length, 1, tab);
      const body = html.indexOf("data-modal-body");
      assert.ok(html.indexOf("overflow-y-auto") < body && html.indexOf('role="tablist"') < html.indexOf("overflow-y-auto"), tab);
      if (tab === "log") {
        assert.ok(!html.includes("data-feedback-privacy") && !html.includes("data-modal-notice"));
        continue;
      }
      const order = [body, html.indexOf("data-feedback-attachments"), html.indexOf("data-modal-notice"), html.indexOf("data-feedback-privacy"), html.indexOf(">Send</button>")];
      assert.ok(order.every((at) => at > 0));
      assert.deepEqual(order, [...order].sort((a, b) => a - b));
    }
  } finally {
    setServerState(useFeedbackConfig, { config: before });
  }
});

test("the log shows each item's status, release and link only when given", () => {
  const items = [
    {
      kind: "feedback" as const, id: "a", at: "2026-01-01T00:00:00Z", title: "Hull hole", category: "bug" as const, user: null,
      attachments: ["image-1.png"],
      issue: { number: 7, state: "open", url: null, labels: [], status: { code: "fix_in_release" as const, label: "Fix expected in release (plugins-1.4.0)", release: ["plugins-1.4.0"], tags: ["Triaged: to be fixed"] } },
      status: { code: "fix_in_release" as const, label: "Fix expected in release (plugins-1.4.0)", release: ["plugins-1.4.0"], tags: ["Triaged: to be fixed"] },
    },
    {
      kind: "crash" as const, id: "fp:1", at: "2026-01-02T00:00:00Z", title: "Conversion to glb failed: a.ifc", category: "crash" as const, user: "u2",
      occurrences: 3,
      issue: { number: 3, state: "open", url: "https://forge.example.com/o/r/issues/3", labels: [], status: { code: "in_progress" as const, label: "Being worked on", release: [], tags: ["Being worked on"] } },
      status: { code: "in_progress" as const, label: "Being worked on", release: [], tags: ["Being worked on"] },
    },
  ];
  const html = renderToStaticMarkup(<FeedbackLogList items={items} everyone={false} onOpenAsset={() => {}} />);
  assert.ok(html.includes('data-status="fix_in_release"') && html.includes('data-release="plugins-1.4.0"'));
  assert.ok(html.includes("issue #7") && !html.includes("issues/7"));
  assert.ok(html.includes('href="https://forge.example.com/o/r/issues/3"') && html.includes("3×"));
  assert.ok(html.includes("Automatic failure report") && html.includes("image-1.png"));
  assert.ok(!html.includes("by u2"));
  assert.ok(renderToStaticMarkup(<FeedbackLogList items={items} everyone onOpenAsset={() => {}} />).includes("by u2"));
  assert.ok(renderToStaticMarkup(<FeedbackLogList items={[]} everyone={false} />).includes("data-feedback-log-empty"));
});

test("the admin switch says where items go and whether users see the button", () => {
  const settings = { enabled: true, offered: false, notes_to_tracker: false, target: { kind: "forgejo", repo: "o/r", ready: false }, categories: [] };
  const html = renderToStaticMarkup(<FeedbackSwitchView settings={settings} busy={false} error={null} onToggle={() => {}} />);
  assert.ok(html.includes("o/r") && html.includes("not ready") && html.includes("Users don&#x27;t see"));
  const none = renderToStaticMarkup(
    <FeedbackSwitchView settings={{ ...settings, target: { kind: "disabled", repo: "", ready: false } }} busy={false} error={null} onToggle={() => {}} />,
  );
  assert.ok(none.includes("no issue target configured"));
});

test("wiring: the status item, the offer flag, the draft store and the recording state", () => {
  assert.ok((CORE_STATUS_ITEM_IDS as readonly string[]).includes("feedback"));
  assert.equal(feedbackOffered(), false);
  useFeedbackConfig.setState({ config: { enabled: true } });
  assert.equal(feedbackOffered(), true);
  useFeedbackConfig.setState({ config: null });
  useFeedbackDraft.getState().set({ summary: "x", category: "docs" });
  assert.equal(useFeedbackDraft.getState().category, "docs");
  useFeedbackDraft.getState().reset();
  assert.equal(useFeedbackDraft.getState().summary, "");
  assert.equal(recordingState().active, false);
  setRecordingState({ active: true, startedAt: 1 });
  assert.equal(recordingState().active, true);
  setRecordingState({ active: false, startedAt: null });
  assert.equal(elapsedLabel(65_000), "1:05");
});
