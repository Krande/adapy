// The Section planes panel, the section strip, the section commands and the FEM concepts panel follow what
// the viewport on screen shows: a plane is offered with a CAD model, a FEA model or a FEA result on
// either renderer, and "Load a model" is said only over an empty scene.
//
// Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom).
import assert from "node:assert/strict";
import {test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: SectionPlanesPanel} = await import("@/components/info_box_scene/SectionPlanesPanel");
const {default: FemConceptsPanel} = await import("@/components/simulation/FemConceptsPanel");
const {SectionToolbar} = await import("@/layout/ModeToolbars");
const C = await import("@/layout/commands");
const {CORE_COMMAND_IDS: ID} = await import("@/layout/coreCommandIds");
const {registerCoreCommands} = await import("@/layout/coreCommands");
const {useSectionStore} = await import("@/state/sectionStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
import type {ModelBounds, ViewportKind} from "@/viewport/api/viewportApi";

const NO_MODEL = "Load a model to add section planes.";
const NO_FEM_MODEL = "Load a model to view its FEM concepts.";

/** A viewport that shows what `show` was last given. */
function viewport(kind: ViewportKind) {
    const listeners = new Set<() => void>();
    let box: ModelBounds | null = null;
    return {
        api: {
            kind, unavailable: () => null, modelBounds: () => box,
            onModelBoundsChange: (l: () => void) => (listeners.add(l), () => void listeners.delete(l)),
            // Adding a plane is an undo step, which asks the viewport for its state around it.
            captureState: () => ({selected: 0}),
            stateChange: () => ({selection: false, visibility: false, hidden: 0, shown: 0, after: () => ({selected: 0})}),
            restoreState: () => {},
        } as never,
        show: (b: ModelBounds | null) => {
            box = b;
            listeners.forEach((l) => l());
        },
        listeners,
    };
}

async function mounted(run: (host: {text: () => string; buttons: () => string[]; ranges: () => {min: number; max: number}[]}) => Promise<void>) {
    C.resetCommands();
    registerCoreCommands();
    useSectionStore.setState({planes: [], activeId: null});
    const container = dom.container();
    const root = createRoot(container as unknown as Element);
    const all = (tag: string) => {
        const out: InstanceType<typeof dom.MiniElement>[] = [];
        const walk = (n: InstanceType<typeof dom.MiniElement>) => n.childNodes.forEach((c) => {
            if (!(c instanceof dom.MiniElement)) return;
            if (c.tagName === tag.toUpperCase()) out.push(c);
            walk(c);
        });
        walk(container);
        return out;
    };
    try {
        await act(async () => root.render(React.createElement(React.Fragment, null,
            React.createElement(SectionPlanesPanel), React.createElement(SectionToolbar, {}), React.createElement(FemConceptsPanel))));
        await run({
            text: () => container.textContent ?? "",
            // The three buttons that add a plane, by what is written on them, while they can be pressed.
            buttons: () => all("button").filter((b) => /^(\+ )?[XYZ]$/.test(b.textContent ?? "") && b.getAttribute("disabled") === null).map((b) => b.textContent!),
            ranges: () => all("input").filter((i) => (i as unknown as {type?: string}).type === "range").map((i) => ({min: Number(i.getAttribute("min")), max: Number(i.getAttribute("max"))})),
        });
    } finally {
        await act(async () => root.unmount());
        useSectionStore.setState({planes: [], activeId: null});
        C.resetCommands();
    }
}

for (const kind of ["three", "native"] as const) {
    test(`${kind}: planes are offered while a model is on screen, and "Load a model" is said only without one`, async () => {
        const v = viewport(kind);
        const release = setActiveViewport(v.api);
        try {
            await mounted(async ({text, buttons, ranges}) => {
                assert.ok(text().includes(NO_MODEL));
                assert.ok(text().includes(NO_FEM_MODEL));
                assert.deepEqual(buttons(), [], "nothing to add a plane to");
                assert.equal(C.runCommand(ID.sectionX), false);
                assert.equal(C.runCommand(ID.sectionToggle), false);
                assert.deepEqual(useSectionStore.getState().planes, [], "no plane through the origin of an empty scene");

                await act(async () => v.show([0, 0, 0, 10, 4, 2]));
                assert.ok(!text().includes(NO_MODEL));
                assert.ok(!text().includes(NO_FEM_MODEL));
                assert.deepEqual(buttons(), ["+ X", "+ Y", "+ Z", "X", "Y", "Z"]);

                await act(async () => void C.runCommand(ID.sectionX));
                assert.equal(-useSectionStore.getState().planes[0].constant, 5);
                assert.deepEqual(ranges().map((r) => [r.min, r.max]), [[-1, 11], [-1, 11]], "the panel's slider and the strip's");

                // Another model in its place: both sliders cover the new one.
                await act(async () => v.show([0, 0, 0, 100, 4, 2]));
                assert.deepEqual(ranges().map((r) => [r.min, r.max]), [[-10, 110], [-10, 110]]);

                // Gone: the plane can still be taken away, and no other is offered.
                await act(async () => v.show(null));
                assert.ok(text().includes(NO_MODEL));
                assert.deepEqual(buttons(), []);
                assert.equal(C.runCommand(ID.sectionToggle), true, "the plane there is can still be switched");
                await act(async () => void C.runCommand(ID.sectionClear));
                assert.deepEqual(useSectionStore.getState().planes, []);
            });
        } finally {
            release();
        }
        assert.equal(v.listeners.size, 0, "nothing goes on listening");
    });
}

test("the panel follows a change of renderer", async () => {
    const before = viewport("three"), after = viewport("native");
    before.show([0, 0, 0, 10, 4, 2]);
    const release = setActiveViewport(before.api);
    let releaseAfter = () => {};
    try {
        await mounted(async ({text}) => {
            assert.ok(!text().includes(NO_MODEL));
            await act(async () => void (releaseAfter = setActiveViewport(after.api)));
            assert.ok(text().includes(NO_MODEL), "nothing is on the new one yet");
            await act(async () => after.show([0, 0, 0, 1, 1, 1]));
            assert.ok(!text().includes(NO_MODEL));
        });
    } finally {
        release();
        releaseAfter();
    }
});
