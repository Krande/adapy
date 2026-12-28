// The row of a report opened as it was: while the reporter's display settings are shown, and the user's
// own are therefore not kept, the way back to them can't be dismissed.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire} = await import("../fixtures/miniFocus");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {ReportedViewRow} = await import("@/components/viewer/ReportedViewRow");
const {useAppearanceStore} = await import("@/state/appearanceStore");
const {useModelState} = await import("@/state/modelState");
const {showReportedView, useReportedView} = await import("@/state/reportedView");
const {backToOwnLook, borrowLook} = await import("@/utils/feedback/reportView");

let root: ReturnType<typeof createRoot>;
const buttons = () => dom.miniDocument.body.querySelectorAll("button");
const names = () => buttons().map((b) => b.textContent);
const press = (name: string) => fire(buttons().find((b) => b.textContent === name)!, "onClick");
const text = () => dom.miniDocument.body.querySelectorAll("[data-testid]").map((e) => e.textContent).join("");
const stored = () => localStorage.getItem("ada-appearance") ?? "";

beforeEach(async () => {
    useAppearanceStore.getState().setBackground("#010203");
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(<ReportedViewRow />));
});
afterEach(async () => {
    await act(async () => {
        backToOwnLook();
        useReportedView.setState({notes: null});
    });
    await act(async () => root.unmount());
});

test("dismissed, the row is one line with the way back until the own settings are given back", async () => {
    await act(async () => {
        borrowLook({appearance: {background: "#a0b0c0"}});
        showReportedView(["Opened as reported."]);
    });
    assert.match(text(), /aren't kept until you go back/);
    assert.deepEqual(names(), ["Back to my settings", "Dismiss"]);
    await press("Dismiss");
    assert.equal(text(), "The reporter's display settingsBack to my settings");
    assert.equal(dom.miniDocument.activeElement, buttons()[0]);
    useAppearanceStore.getState().setBackground("#0a0a0a");
    assert.ok(stored().includes("#010203"));
    await press("Back to my settings");
    assert.equal(text(), "");
    assert.equal(useAppearanceStore.getState().background, "#010203");
    useAppearanceStore.getState().setBackground("#040506");
    assert.ok(stored().includes("#040506"));
});

test("going back first leaves what was said, with the focus on Dismiss, which then ends it", async () => {
    await act(async () => {
        borrowLook({});
        showReportedView(["Opened as reported."]);
    });
    await press("Back to my settings");
    assert.equal(text(), "Opened as reported.Dismiss");
    assert.equal(dom.miniDocument.activeElement, buttons()[0]);
    await press("Dismiss");
    assert.equal(text(), "");
});

test("what was said of the models goes with them, the way back stays", async () => {
    await act(async () => {
        useModelState.setState({loadedSourceNames: new Set(["a.glb"])});
        borrowLook({});
        showReportedView(["Opened as reported."]);
    });
    await act(async () => useModelState.setState({loadedSourceNames: new Set()}));
    assert.deepEqual(names(), ["Back to my settings"]);
});
