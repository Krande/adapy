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

// As on the server: test_redact_takes_a_value_whole.
for (const [text, out] of [
  ["token=Bearer s3cr3tVALUE0123 failed", "token=<redacted> failed"],
  ["api_key=Basic Qz7Xw9Kv3J== failed", "api_key=<redacted> failed"],
  ['token=Digest username="Qz7X", response="w9Kv"\nnext', "token=<redacted>\nnext"],
  ["password=my long pass\nnext", "password=<redacted>\nnext"],
  ["password=<redacted> long pass", "password=<redacted>"],
  ["password=x&page=2 failed", "password=<redacted>&page=2 failed"],
  ["token=x&page=2 failed", "token=<redacted>&page=2 failed"],
  ["token=Bearer\nnext", "token=<redacted>\nnext"],
  ["password field is empty", "password field is empty"],
]) {
  test(`a secret's value is scrubbed whole: ${JSON.stringify(text)}`, () => assert.equal(model.scrubText(text), out));
}

test("attachment limits", () => {
  assert.equal(model.imageProblem({ type: "image/svg+xml", size: 10 }, 0), "Attach a PNG, JPEG or WebP image.");
  assert.match(model.imageProblem({ type: "image/png", size: 9 * 1024 * 1024 }, 0) ?? "", /at most 8 MB/);
  assert.match(model.imageProblem({ type: "image/png", size: 10 }, 4) ?? "", /At most 4 images/);
  assert.equal(model.imageProblem({ type: "image/webp", size: 10 }, 1), null);
  assert.equal(model.attachmentsProblem({ images: [10], trace: 10, video: 10 }), null);
  assert.match(model.attachmentsProblem({ images: [1, 1, 1, 1, 1], trace: 0, video: 0 }) ?? "", /At most 4 images: remove 1/);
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
  problems: [],
  refused: [],
  locked: false,
  recording: false,
  dropping: false,
  withScreen: false,
  onChange: () => {},
  onAddFiles: () => {},
  onCapture: () => {},
  onRemoveImage: () => {},
  onRecord: () => {},
  onDropRecording: () => {},
  onWithScreen: () => {},
};

const form = (over: object = {}, draftOver: object = {}) =>
  renderToStaticMarkup(<FeedbackForm {...formProps} {...over} draft={{ ...formProps.draft, ...draftOver }} />);

test("the form: a bug's own fields for a bug only, hints once the user tried to send", () => {
  const bug = form();
  assert.ok(bug.includes("data-feedback-attachments") && bug.includes("data-feedback-record"));
  assert.ok(!bug.includes("data-missing") && !bug.includes("aria-invalid"));
  const loud = form({ touched: true });
  assert.ok(loud.includes('data-missing="summary"') && loud.includes('data-missing="steps"'));
  // Each hint is tied to its field.
  const title = /<input[^>]*data-field="summary"[^>]*>/.exec(loud)![0];
  assert.ok(title.includes('aria-invalid="true"'));
  assert.ok(loud.includes(`<p id="${/aria-describedby="([^"]*)"/.exec(title)![1]}"`));
  const feature = form({}, { category: "feature" });
  assert.ok(feature.includes("data-feedback-capture") && feature.includes("data-feedback-add-image"));
  assert.ok(!feature.includes('data-field="expected"') && !feature.includes("data-feedback-trail") && !feature.includes("data-feedback-steps"));
});

for (const { id: category } of model.CATEGORIES) {
  test(`the form offers Record and the screen video: ${category}`, () => {
    const html = form({}, { category });
    assert.ok(html.includes("data-feedback-record=") && html.includes("Record my screen too"));
    assert.ok(html.includes(category === "bug" ? "while you do the steps again." : "while you show what you mean."));
    const recorded = form({ traceLine: "4.2 s: 1 action", hasVideo: true }, { category });
    assert.ok(recorded.includes("Recorded: 4.2 s: 1 action") && recorded.includes("+ screen video") && recorded.includes("Record again"));
    assert.ok(!recorded.includes("only sent with"));
  });
}

test("the category is a group of native radio buttons with the hints as descriptions", () => {
  const html = form({}, { category: "question" });
  const radios = html.match(/<input type="radio"[^>]*>/g)!;
  assert.equal(radios.length, model.CATEGORIES.length);
  assert.equal(new Set(radios.map((r) => /name="([^"]*)"/.exec(r)![1])).size, 1);
  assert.deepEqual(radios.filter((r) => r.includes("checked")).map((r) => /value="([^"]*)"/.exec(r)![1]), ["question"]);
  for (const r of radios) assert.ok(html.includes(`<span id="${/aria-describedby="([^"]*)"/.exec(r)![1]}"`));
});

test("the steps are folded while a trail or a recording covers them, open and needed otherwise", () => {
  const state = (html: string) => /data-feedback-steps="(\w+)"/.exec(html)?.[1];
  const optional = (html: string) => /in words <span[^>]*>\(optional\)/.test(html);
  assert.equal(state(form()), "folded");
  for (const html of [form({ trailSteps: 0 }), form({}, { includeTrail: false })]) {
    assert.equal(state(html), "open");
    assert.ok(!optional(html));
  }
  assert.equal(state(form({ trailSteps: 0, traceLine: "1 s" })), "folded");
  // Text is never hidden; and the server may ask for steps the form held for covered.
  const written = form({}, { steps: "Open the file" });
  assert.ok(state(written) === "open" && optional(written));
  const refused = form({ refused: ["steps"] });
  assert.ok(state(refused) === "open" && refused.includes('data-missing="steps"'));
  assert.equal(state(form({}, { category: "docs" })), undefined);
});

test("the action trail has a line only when it has steps", () => {
  assert.ok(form().includes("Send my last 3 steps in the viewer along"));
  assert.ok(form({ trailSteps: 1 }).includes("Send my last step in the viewer along"));
  assert.ok(!form({ trailSteps: 0 }).includes("data-feedback-trail"));
});

test("attachment problems are an alert right under the images, before the recording", () => {
  const html = form({ problems: ["At most 4 images."], traceLine: "1 s", images: [{ dataUrl: "data:image/png;base64,AAAA", name: "a.png", bytes: 3 }] });
  const order = ["data-feedback-images", 'role="alert"', "data-feedback-recording"].map((s) => html.indexOf(s));
  assert.ok(order.every((at) => at > 0));
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
});

const text = (html: string) => html.replace(/<[^>]*>/g, "").replace(/&#x27;/g, "'");

test("the privacy note follows the server's setting, word for word", () => {
  const kept = "Images, recordings, console lines and the model's name and path stay on this server, visible to you and its administrators.";
  assert.equal(
    text(renderToStaticMarkup(<FeedbackPrivacyNote notesToTracker />)),
    `Your title and notes go to the issue tracker, where the maintainers see them. Don't write secrets, customer or project names you would not put there. ${kept}`,
  );
  assert.equal(
    text(renderToStaticMarkup(<FeedbackPrivacyNote notesToTracker={false} />)),
    `Your title goes to the issue tracker, where the maintainers see it; your notes stay on this server. Keep secrets and customer or project names out of the title. ${kept}`,
  );
});

test("the privacy note says that the console lines and the trace are attached to the issue when they are", () => {
  assert.equal(
    text(renderToStaticMarkup(<FeedbackPrivacyNote notesToTracker logsToTracker />)),
    "Your title and notes go to the issue tracker, where the maintainers see them. Don't write secrets, customer or project names you would not put there. " +
      "The console lines and the recording's trace are attached to the issue too, without the names of the models your feedback refers to. " +
      "Images, screen recordings and the model's name and path stay on this server, visible to you and its administrators.",
  );
});

test("every text field of the form carries the shared field style", () => {
  const fields = form({ trailSteps: 0 }).match(/<(input|textarea)[^>]*data-field=[^>]*>/g) ?? [];
  assert.equal(fields.length, 4);
  for (const f of fields) assert.ok(f.includes(`class="${FIELD_CLASS} `), f);
});

test("the panel has one scroll area; the tabs and the privacy note are outside it, the note above the buttons", () => {
  const before = useFeedbackConfig.getState().config;
  setServerState(useFeedbackConfig, { config });
  try {
    for (const tab of ["send", "log"] as const) {
      const html = renderToStaticMarkup(<FeedbackPanel onClose={() => {}} tab={tab} />);
      assert.equal(html.match(/overflow(-y)?-(auto|scroll)/g)?.length, 1, tab);
      assert.ok(html.indexOf("data-ada-panel-body") < html.indexOf('role="dialog"'), "a shell's body palette reaches the dialog");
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
  assert.ok(html.includes('href="https://forge.example.com/o/r/issues/3"') && html.includes("3 times"));
  assert.ok(html.includes("Automatic failure report") && html.includes("image-1.png"));
  assert.ok(!html.includes("by u2"));
  // The release has a place of its own, and is not said twice.
  assert.ok(html.includes(">Fix expected in release</span>") && html.includes("Triaged: to be fixed"));
  const none = renderToStaticMarkup(<FeedbackLogList items={[{ ...items[0], issue: null }]} everyone={false} assetProblems={{ a: "image-1.png could not be opened." }} />);
  assert.ok(none.includes("No issue yet") && none.includes('role="alert"'));
  assert.ok(renderToStaticMarkup(<FeedbackLogList items={items} everyone onOpenAsset={() => {}} />).includes("by u2"));
  assert.ok(renderToStaticMarkup(<FeedbackLogList items={[]} everyone={false} />).includes("data-feedback-log-empty"));
});

/** The contrast of two colours given as sRGB hex. */
function contrast(a: string, b: string): number {
  const l = (hex: string) => {
    const [r, g, bl] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [l(a), l(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

test("status and tag colours are opaque and reach 4.5:1", () => {
  // Tailwind's palette as sRGB.
  const hex: Record<string, string> = {
    "emerald-900": "#004f3b", "emerald-100": "#d0fae5", "sky-900": "#024a70", "sky-100": "#dff2fe", "amber-900": "#7b3306", "amber-100": "#fef3c6",
    "red-900": "#82181a", "red-100": "#ffe2e2", "gray-700": "#364153", "gray-200": "#e5e7eb",
  };
  for (const cls of Object.values(model.TONE_CLASS)) {
    const [, bg, fg] = /^bg-([a-z]+-\d+) text-([a-z]+-\d+)$/.exec(cls)!;
    assert.ok(contrast(hex[bg], hex[fg]) >= 4.5, cls);
  }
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
