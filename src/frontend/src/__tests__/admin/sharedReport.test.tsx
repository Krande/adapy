// The admin's side of a shared model: which file "Open as reported" opens, the download, who opened it,
// stopping it, and the switch with its limits.

import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest", innerWidth: 1280});
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: IssueReportsTab} = await import("@/components/admin/IssueReportsTab");
const {default: ShareSettingsSection, gbToBytes} = await import("@/components/admin/ShareSettingsSection");
const {setDialogHost} = await import("@/plugins/dialogs");
const {copyOf, sourceOf, whyNoneOpens} = await import("@/utils/feedback/reportedModels");
const {endedForAdmin, sharingInWords, stopQuestion} = await import("@/utils/feedback/shareWords");
type ReportedModel = import("@/services/api/issueReports").ReportedModel;
type SharedFile = import("@/services/api/feedback").SharedFile;

const ID = "00000000-0000-4000-8000-000000000001";
const GIB = 1024 ** 3;
const row = {id: ID, created_at: "2026-01-01T00:00:00Z", user_sub: "u", user_name: null, summary: "A made-up title", post_status: "posted"};
const REPORT = {...row, env: {}, model: {}, assets: {}, trail: [], console_errors: [], what_happened: "", expected: "", steps: ""};
const file = (over: Partial<SharedFile> = {}): SharedFile => ({id: "f0", model: 0, name: "a.glb", size: 2048, state: "shared", reason: null, opens: "viewer", ...over});
const OPENINGS = [
    {id: "o2", file: "f0", user_sub: "admin-1", user_name: "First Admin", kind: "download", at: "2026-01-03T10:00:00Z", last_at: "2026-01-03T10:00:00Z"},
    {id: "o1", file: "f0", user_sub: "admin-2", user_name: null, kind: "view", at: "2026-01-02T10:00:00Z", last_at: "2026-01-02T10:00:00Z"},
];
const SHARE = {
    shared: true, files_shared: 1, files_waiting: 0, expires_at: null, ended_at: null as string | null, ended_by: null as string | null, end_reason: null as string | null, deleted: false,
    opened: {count: 2, last_at: "2026-01-03T10:00:00Z"}, files: [file()], openings: OPENINGS,
};
let share: typeof SHARE | null;
let models: ReportedModel[];
let settings = {enabled: false, max_bytes: 2 * GIB, total_bytes: 50 * GIB, used_bytes: 3 * GIB, max_bytes_limit: 5 * GIB};
let calls: string[] = [];
let openStatus = 201;
globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
    const [u, method] = [decodeURIComponent(String(url)).replace(/^.*\/api\//, ""), init?.method ?? "GET"];
    calls.push(`${method} ${u}${init?.body ? ` ${init.body}` : ""}`);
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
    if (u.includes("/open")) return json(openStatus === 201 ? {scope: `report:${ID}.o3`, key: "f0.glb", name: "a.glb", opens: "viewer"} : {detail: "over"}, openStatus);
    if (u.endsWith("/share")) {
        if (method === "DELETE") share = {...SHARE, shared: false, ended_at: "2026-01-04T10:00:00Z", ended_by: "admin", end_reason: "withdrawn", deleted: true};
        return share ? json(share) : json({detail: "nothing is shared"}, 404);
    }
    if (u.endsWith("/models")) return json({models});
    if (u.endsWith("share-settings")) {
        if (method === "PUT") settings = {...settings, ...JSON.parse(String(init?.body))};
        return json(settings);
    }
    if (u.includes("/blobs/")) return new Response("bytes");
    if (u.includes("issue-reports?")) return json({reports: [row], public_url_configured: true});
    return json(REPORT);
}) as typeof fetch;

let root: ReturnType<typeof createRoot>;
const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
const one = (sel: string) => all(sel)[0] ?? assert.fail(`no ${sel}`);
async function mount(el: React.ReactElement) {
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(el));
    await settle(30);
}
beforeEach(() => {
    calls = [];
    openStatus = 201;
    share = SHARE;
    models = [{index: 0, kind: "stored", path: "parts/a.glb", state: "refused", reason: "personal"}];
    setDialogHost({confirm: async () => true});
});
afterEach(() => act(async () => root.unmount()));

test("which of the two is opened", async () => {
    const m = (state: ReportedModel["state"], over: Partial<ReportedModel> = {}): ReportedModel => ({index: 0, kind: "stored", path: "a.glb", state, ...over});
    assert.equal(sourceOf(m("ok"), file()), "original");
    assert.equal(sourceOf(m("ok", {unverified: true}), file()), "copy");
    assert.equal(sourceOf(m("changed"), file()), "copy");
    assert.equal(sourceOf(m("changed"), null), "original");
    assert.equal(sourceOf(m("gone"), file()), "copy");
    assert.equal(sourceOf(m("gone"), file({opens: "download"})), null);
    assert.equal(sourceOf(m("refused"), null), null);
    // By the model's place in the report; one that is not there, or no longer shared, is none.
    assert.equal(copyOf(m("gone", {index: 1}), {shared: true, files: [file()]}), null);
    assert.equal(copyOf(m("gone"), {shared: true, files: [file({state: "copying", opens: null})]}), null);
    assert.equal(copyOf(m("gone"), {shared: false, files: [file()]}), null);
    assert.equal(whyNoneOpens([m("gone")], {shared: true, files: [file()]}), null);
    await mount(<div />);
});

test("the report says what is shared, who opened it and when; looking opens nothing", async () => {
    await mount(<IssueReportsTab embedded initialReportId={ID} />);
    assert.equal(one("[data-model-state]").getAttribute("data-model-source"), "copy");
    assert.match(one("[data-shared-copy]").textContent, /^Open as reported opens the shared copy\. 2 KB/);
    assert.ok(!one("[data-open-as-reported]").hasAttribute("disabled"));
    const sharing = one("[data-report-sharing]").textContent;
    assert.match(sharing, /Model shared, opened 2 times/);
    assert.match(sharing, /First Admin downloaded a\.glb,.+admin-2 opened a\.glb,/);
    assert.ok(!sharing.includes("f0"));
    assert.ok(!calls.some((c) => c.includes("/open")));
});

test("before anything is opened, the page says what the button will open", async () => {
    const said = async (state: ReportedModel["state"]) => {
        models = [{index: 0, kind: "stored", path: "parts/a.glb", state}];
        await mount(<IssueReportsTab embedded initialReportId={ID} />);
        const text = one("[data-shared-copy]").textContent;
        await act(async () => root.unmount());
        return text;
    };
    assert.match(await said("ok"), /^Open as reported opens the original: it is unchanged\. A shared copy is there too\./);
    assert.match(await said("changed"), /^Open as reported opens the shared copy: the file as it was when the report was sent\./);
    await mount(<div />);
});

test("the end of a sharing speaks of as many models as there were", async () => {
    const over = (n: number, by: string, reason = "withdrawn") => ({...SHARE, shared: false, files_shared: 0, ended_at: "2026-01-04T10:00:00Z", ended_by: by as never, end_reason: reason as never, files: Array.from({length: n}, () => file())});
    const [one1, two] = [over(1, "reporter"), over(2, "reporter")];
    assert.match(sharingInWords(two, true), /^You stopped sharing the models on .+ They were opened 2 times.+ the copies any more; they are still being deleted\.$/);
    assert.match(sharingInWords(one1, true), /^You stopped sharing the model on .+ It was opened 2 times.+ the copy any more; it is still/);
    assert.match(sharingInWords(two, false), /^The reporter stopped sharing the models on /);
    assert.match(sharingInWords(over(2, "admin"), false), /^An administrator stopped sharing the models on /);
    // A list says only that it ended, not of how many: no number is made up.
    assert.match(sharingInWords({...two, files: undefined}, true), /^You stopped sharing on /);
    assert.deepEqual([one1, two, over(2, "admin"), over(2, "reporter", "expired")].map(endedForAdmin), [
        "The reporter has stopped sharing this model.",
        "The reporter has stopped sharing these models.",
        "An administrator has stopped sharing these models.",
        "The sharing of these models has ended.",
    ]);
    assert.match(stopQuestion(2).title, /the models\?/);
    await mount(<div />);
});

test("nothing shared: the report is as it was", async () => {
    share = null;
    await mount(<IssueReportsTab embedded initialReportId={ID} />);
    assert.deepEqual([all("[data-report-sharing]").length, all("[data-shared-copy]").length], [0, 0]);
    assert.ok(one("[data-open-as-reported]").hasAttribute("disabled"));
    assert.equal(all('[role="alert"]').length, 0);
});

test("the copy is downloaded by its opening; one that is over is said, once", async () => {
    await mount(<IssueReportsTab embedded initialReportId={ID} />);
    openStatus = 410;
    share = {...SHARE, shared: false, ended_at: "2026-01-04T10:00:00Z", ended_by: "reporter", end_reason: "withdrawn"};
    await fire(one("[data-download-copy]"), "onClick");
    const told = () => one("[data-reported-models]").textContent.split("The reporter has stopped sharing this model.").length - 1;
    for (let i = 0; i < 100 && (!told() || all("[data-download-copy]").length); i++) await settle(20);
    assert.equal(told(), 1);
    assert.deepEqual(calls.filter((c) => c.includes("/open")), [`POST feedback/${ID}/share/files/f0/open {"kind":"download"}`]);
    await settle(20);
    assert.equal(all("[data-download-copy]").length, 0);
});

test("an admin stops the sharing", async () => {
    await mount(<IssueReportsTab embedded initialReportId={ID} />);
    await fire(one("[data-stop-sharing]"), "onClick");
    await settle(30);
    assert.ok(calls.includes(`DELETE feedback/${ID}/share`));
    assert.match(one("[data-report-sharing]").textContent, /An administrator stopped sharing the model/);
    assert.ok(one("[data-open-as-reported]").hasAttribute("disabled"));
});

test("the switch is off until it is turned on, with the limits and the room used", async () => {
    await mount(<ShareSettingsSection />);
    const toggle = one("[data-share-switch]") as unknown as {checked: boolean} & ReturnType<typeof one>;
    assert.equal(toggle.checked, false);
    assert.match(one("[data-share-used]").textContent, /^3 GB of 50 GB used/);
    await fire(toggle, "onChange", {target: {checked: true}});
    await settle();
    assert.ok(calls.includes('PUT admin/feedback/share-settings {"enabled":true}'));
    assert.equal((one("[data-share-switch]") as unknown as {checked: boolean}).checked, true);
    await fire(one("[data-share-max]"), "onChange", {target: {value: "6"}});
    assert.match(one('[role="alert"]').textContent, /5 GB at most/);
    await fire(one("[data-share-max]"), "onChange", {target: {value: "0,5"}});
    assert.equal(all('[role="alert"]').length, 0);
    await fire(one("form"), "onSubmit");
    await settle();
    assert.deepEqual(calls.at(-1), `PUT admin/feedback/share-settings {"max_bytes":${GIB / 2}}`);
    assert.deepEqual([gbToBytes("x"), gbToBytes(""), gbToBytes("-1"), gbToBytes("1.5")], [null, null, null, 1.5 * GIB]);
});
