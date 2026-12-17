// What a bulk load costs the Scene tree, counted: react-arborist builds a row object for every node
// of every model whenever the tree's data or any of its props changes identity, shown or not. Doing
// that once per loaded model, and once per render of the panel, was 7 s of a 144-model load. The
// tree is mounted for real (react-dom/client over fixtures/miniDom) and fed models as a bulk load
// feeds them; every row object arborist builds reads its node's `id`, which is counted here.
import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const g = globalThis as Record<string, unknown>;
g.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
};
// A row's drag preview (react-dnd), made when a row mounts.
g.Image ??= class {
    src = "";
};

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { default: TreeViewComponent } = await import("@/components/tree_view/TreeViewComponent");
const { useTreeViewStore } = await import("@/state/treeViewStore");
const { useModelState } = await import("@/state/modelState");
const { setBulkLoadActive } = await import("@/state/bulkLoadStore");

type Row = import("@/components/tree_view/CustomNode").TreeNodeData;
type Props = import("@/components/tree_view/TreeViewComponent").SceneTreeProps;

// The panel measures itself to size the tree: a size, so there are rows to draw.
Object.defineProperty(dom.MiniElement.prototype, "offsetHeight", {
    configurable: true,
    get(this: InstanceType<typeof dom.MiniElement>) {
        return this.getAttribute("class")?.startsWith("h-full") ? 600 : 40;
    },
});

const NODES_PER_MODEL = 40;
const MODELS = 24;

/** How many times the first model's last node was made a row: once per build of the whole tree. */
let builds = 0;
/** Every row object built, of any model. */
let rows = 0;

/** A model's root with its nodes under it, closed as loaded models are: none of them is drawn. */
function model(index: number): Row {
    const children = Array.from({ length: NODES_PER_MODEL }, (_, k): Row => {
        const id = `m${index}/n${k}`;
        const row = { name: `node ${k}`, children: [] } as unknown as Row;
        Object.defineProperty(row, "id", {
            enumerable: true,
            get: () => {
                rows++;
                if (index === 0 && k === NODES_PER_MODEL - 1) builds++;
                return id;
            },
        });
        return row;
    });
    return { id: `m${index}`, name: `model ${index}`, children };
}

function setModels(models: Row[]): void {
    useTreeViewStore.setState({ treeData: { id: "root", name: "root", children: models } });
    // The panel also shows how many sources are loaded: a second reason to render per model.
    useModelState.setState({ loadedSourceNames: new Set(models.map((m) => String(m.id))) });
}

const panel = (props?: Props) => React.createElement(AdaViewerProvider, null, React.createElement(TreeViewComponent, props));

async function mount(props?: Props) {
    const root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(panel(props)));
    return root;
}

test("a bulk load builds the tree's rows a few times, not once per model", async () => {
    setModels([]);
    const root = await mount();
    const models: Row[] = [];
    builds = rows = 0;
    const began = performance.now();
    await act(async () => setBulkLoadActive(true));
    for (let i = 0; i < MODELS; i++) {
        models.push(model(i));
        await act(async () => setModels([...models]));
    }
    const during = builds;
    await act(async () => setBulkLoadActive(false));
    const seconds = (performance.now() - began) / 1000;
    // The rows are taken at most every 1.5 s while models arrive, and once when the load ends.
    const allowed = 2 + Math.ceil(seconds / 1.5);
    assert.ok(builds >= 1, "the tree shows the models once the load has ended");
    assert.ok(during <= allowed && builds <= allowed + 1, `${builds} builds of the whole tree for ${MODELS} models in ${seconds.toFixed(1)} s`);
    assert.ok(rows <= (allowed + 1) * MODELS * NODES_PER_MODEL * 2, `${rows} row objects built for ${MODELS * NODES_PER_MODEL} nodes`);
    await act(async () => root.unmount());
});

test("a render of the panel with the same models builds no rows", async () => {
    const models = Array.from({ length: 6 }, (_, i) => model(i));
    setModels(models);
    // A filter that leaves a root out: its toggle's text is asked for in every render of the panel,
    // which is how the renders are counted. The filter answers with a new list each call.
    let renders = 0;
    const props: Props = {
        rootFilter: (roots) => ({ shown: roots.slice(0, -1), hidden: 1 }),
        rootFilterLabels: { showAll: (hidden) => (renders++, `${hidden} more`), filter: "all" },
    };
    const root = await mount(props);
    builds = rows = renders = 0;
    // What renders the panel again without changing its rows: the loaded count, and its parent.
    for (let i = 0; i < 5; i++) {
        await act(async () => useModelState.setState({ loadedSourceNames: new Set(Array.from({ length: i + 7 }, (_, k) => `s${k}`)) }));
    }
    for (let i = 0; i < 3; i++) await act(async () => root.render(panel(props)));
    assert.ok(renders >= 8, `the panel rendered each time (${renders})`);
    assert.equal(builds, 0, "the panel rendered, and arborist rebuilt every row");
    assert.equal(rows, 0);
    await act(async () => root.unmount());
});
