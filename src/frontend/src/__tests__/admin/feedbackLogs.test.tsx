// Admin > Issues: the setting that attaches a report's console lines and trace to its issue, mounted over a
// stand-in server; and Admin > Reports: what became of one report's.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const { fire, settle } = await import("../fixtures/miniFocus");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { renderToStaticMarkup } = await import("react-dom/server");
const { default: FeedbackSwitchSection } = await import("@/components/admin/FeedbackSwitchSection");
const { IssueReportDetail } = await import("@/components/admin/IssueReportsTab");
const { logsInWords } = await import("@/utils/feedback/logsWords");
type El = InstanceType<typeof dom.MiniElement>;

(globalThis.window as unknown as { COMMS_MODE?: string }).COMMS_MODE = "rest";

let settings: Record<string, unknown>;
let puts: unknown[] = [];
let refuse: number | null = null;
globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (!String(url).endsWith("/admin/feedback/settings")) return json({ detail: "gone" }, 404);
  if (init?.method === "PUT") {
    const change = JSON.parse(String(init.body));
    puts.push(change);
    if (refuse) return json({ detail: "not now" }, refuse);
    settings = { ...settings, ...change, logs_state: change.attach_logs ? "attached" : "off" };
  }
  return json(settings);
}) as typeof fetch;

let root: ReturnType<typeof createRoot> | null = null;
const one = (sel: string): El => {
  const el = dom.miniDocument.body.querySelectorAll(sel)[0];
  assert.ok(el, `no ${sel}`);
  return el;
};
const block = () => one("[data-feedback-logs]");
const box = () => block().querySelectorAll("input")[0];
const words = () => one("[data-feedback-switch]").textContent;

async function open() {
  root = createRoot(dom.container() as unknown as Element);
  await act(async () => root!.render(<FeedbackSwitchSection />));
  await settle();
}

beforeEach(() => {
  puts = [];
  refuse = null;
  settings = { enabled: true, offered: true, notes_to_tracker: true, attach_logs: false, logs_state: "off", target: { kind: "forgejo", repo: "o/r", ready: true }, categories: [] };
});
afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
});

const checked = () => (box() as unknown as { checked: boolean }).checked;
const turn = (on: boolean) => fire(box(), "onChange", { target: { checked: on } });

test("it is off by default, and then no state is shown", async () => {
  await open();
  assert.equal(checked(), false);
  assert.equal(block().getAttribute("data-feedback-logs"), "off");
  assert.ok(block().textContent.includes("to a private repository only") && !block().textContent.includes("ttached:"));
  assert.ok(words().includes("images, recordings and traces stay on this server."));
});

test("switching it on and off sends that alone, and shows what the server says", async () => {
  await open();
  await turn(true);
  await settle();
  assert.deepEqual(puts, [{ attach_logs: true }]);
  assert.equal(checked(), true);
  assert.ok(block().textContent.includes("Will be attached: the repository is private."));
  assert.ok(words().includes("images and screen recordings stay on this server."));
  await turn(false);
  await settle();
  assert.deepEqual(puts[1], { attach_logs: false });
  assert.equal(checked(), false);
  await fire(one("[data-feedback-switch]").querySelectorAll("input")[0], "onChange", { target: { checked: false } });
  await settle();
  assert.deepEqual(puts[2], { enabled: false });
});

for (const [state, says] of [
  ["public", "Not attached: the repository is public."],
  ["unknown", "Not attached: whether the repository is private can't be told."],
  ["no_files", "Not attached: this kind of issue tracker can't take files."],
  ["no_target", "Not attached: no issue target is ready."],
]) {
  test(`on, and nothing is attached: ${state}`, async () => {
    settings = { ...settings, attach_logs: true, logs_state: state };
    await open();
    assert.equal(checked(), true);
    assert.ok(block().textContent.includes(says));
    assert.ok(words().includes("images, recordings and traces stay on this server."));
  });
}

test("on a GitHub target it says who can open the file and what the token needs, on no other", async () => {
  await open();
  assert.equal(dom.miniDocument.body.querySelectorAll("[data-feedback-logs-github]").length, 0);
  await act(async () => root?.unmount());
  settings = { ...settings, attach_logs: true, logs_state: "attached", target: { kind: "github", repo: "o/r", ready: true } };
  await open();
  const says = one("[data-feedback-logs-github]").textContent;
  assert.ok(says.includes("only people with write access to the repository can open it") && says.includes("Contents: Read and write"));
  assert.ok(block().textContent.includes("Will be attached: the repository is private."));
});

test("a change that fails says so and leaves the box as it was", async () => {
  refuse = 500;
  await open();
  await turn(true);
  await settle();
  assert.equal(checked(), false);
  assert.ok(one('[role="alert"]').textContent.includes("not now"));
});

test("a server without the setting shows no box for it", async () => {
  const { attach_logs: _a, logs_state: _l, ...older } = settings;
  settings = older;
  await open();
  assert.equal(dom.miniDocument.body.querySelectorAll("[data-feedback-logs]").length, 0);
});

test("a report says whether its logs were attached, or why not", () => {
  const no = (reason: string, http?: number) => logsInWords({ told: true, state: "not_attached", reason, http });
  assert.equal(logsInWords(null), null);
  assert.equal(logsInWords({ told: true }), "attached once the issue is posted.");
  assert.equal(logsInWords({ state: "attached" }), "attached to the issue.");
  assert.equal(logsInWords({ state: "attached", issue_says: false }), "attached to the issue, but its text could not be changed to say so.");
  assert.equal(logsInWords({ state: "attached", on_release: true }), "linked from the issue, on the draft release \u201cFeedback logs\u201d.");
  assert.ok(logsInWords({ state: "attached", on_release: true, issue_says: false })!.includes("could not be changed to link the file"));
  assert.ok(no("no_right", 403)!.startsWith("not attached: the token may not write contents"));
  assert.ok(logsInWords({ state: "sending" })!.startsWith("being attached."));
  assert.equal(no("public"), "not attached: the repository is public.");
  assert.equal(no("refused", 422), "not attached: the tracker refused the file (422).");
  assert.ok(no("no_answer")!.includes("Look at the issue, or on GitHub at the draft release"));
  assert.equal(no("something new"), "not attached: the reason is not known.");
  // Every reason the server gives (feedback_logs.REASONS) has words of its own.
  for (const r of ["off", "not_told", "nothing", "no_files", "public", "unknown", "too_large", "refused", "no_right", "no_release", "no_answer", "error"]) assert.ok(!no(r)!.includes("is not known."), r);

  const report = {
    id: "r1", created_at: "", user_sub: "u", user_name: null, user_email: null, summary: "s", what_happened: "w", expected: "e", steps: "", trail: [], console_errors: [],
    env: {}, model: null, assets: {}, post_status: "posted" as const, post_error: null, issue_number: 1, issue_url: null,
  };
  const html = (logs?: object) => renderToStaticMarkup(<IssueReportDetail report={{ ...report, tracker_logs: logs } as never} screenshotUrl={null} onDownload={() => {}} onReplay={null} onRepost={() => {}} />);
  assert.ok(html({ state: "not_attached", reason: "not_told" }).includes("Console lines and trace: not attached: the reporter was not told that they would be."));
  assert.ok(!html().includes("data-tracker-logs"));
});
