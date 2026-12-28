// Admin > Reports in the viewer, on a phone, where its window covers the view: it goes away once a
// report's model is on screen, and stays with the reason when none is.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest", innerWidth: 390});
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: IssueReportsTab} = await import("@/components/admin/IssueReportsTab");
const reveal = await import("@/layout/reveal");
const {capabilities} = await import("@/services/capabilities");
const {issueReportsApi} = await import("@/services/api/issueReports");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useModelState} = await import("@/state/modelState");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");

const ID = "00000000-0000-4000-8000-000000000001";
const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
let root: ReturnType<typeof createRoot>;
afterEach(() => act(async () => root.unmount()));

test("the window stays with the reason when no model loads, and goes when one does", async () => {
    let loads = false;
    const hidden: string[] = [];
    reveal.setPanelController({hide: (id: string) => id !== "core:admin" || hidden.push(id) > 0} as never);
    const row = {id: ID, created_at: "2026-01-01T00:00:00Z", user_sub: "u", user_name: null, summary: "A made-up title", post_status: "posted"};
    Object.assign(issueReportsApi, {
        list: async () => ({reports: [row], public_url_configured: true}),
        get: async () => ({...row, env: {}, model: {}, assets: {}, trail: [], console_errors: [], what_happened: "", expected: "", steps: ""}),
        models: async () => ({models: [{kind: "stored", path: "a.glb", scope: "shared", state: "ok"}]}),
    });
    (capabilities.files as unknown as Record<string, unknown>).listFiles = async () => [{key: "a.glb", size: 1}];
    useNativeViewport.setState({state: "active"} as never);
    setActiveViewport({kind: "native", cameraPose: () => null, clearModels: () => {}, selectionCount: () => 0} as never);
    useLoadQueueStore.setState({
        enqueue: ({name}: {name: string}) => {
            if (loads) useModelState.setState({loadedSourceNames: new Set([name]), loadedSourceName: name});
            else useLoadQueueStore.setState({errors: [{name, message: "the file is cut short"}] as never});
        },
    } as never);
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(<IssueReportsTab embedded initialReportId={ID} />));
    await settle(50);
    const press = async () => {
        await fire(all("[data-open-as-reported]")[0], "onClick");
        for (let i = 0; i < 300 && all("[data-open-as-reported]")[0].textContent === "Opening…"; i++) await settle(20);
    };
    await press();
    assert.match(all("[data-reported-models]")[0].textContent, /a\.glb could not be opened: the file is cut short/);
    assert.deepEqual(hidden, []);
    loads = true;
    await press();
    assert.deepEqual(hidden, ["core:admin"]);
    assert.ok(!/cut short/.test(all("[data-reported-models]")[0].textContent));
});
