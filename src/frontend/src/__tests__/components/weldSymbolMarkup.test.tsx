// Weld symbols are drawn from the weld type. Markup that comes with the data (`symbol_svg`, in a GLB's
// object metadata or a server result) is not inserted in the page.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { default: WeldRows } = await import("@/components/info_box_selected_object/WeldRows");
const { default: FocusedJoints } = await import("@/components/info_box_scene/joints/FocusedJoints");
const { WeldsList } = await import("@/components/component_view/ConnectionBuilder");
const { useConnectionGraphStore } = await import("@/state/connectionGraphStore");
const { useJointFocusStore } = await import("@/state/jointFocusStore");
const { useLineageStore } = await import("@/state/lineageStore");
const { useModelState } = await import("@/state/modelState");
const { registerLineageFromExtension } = await import("@/utils/lineage/registerLineageFromExtension");
const { weldSymbolSvg } = await import("@/utils/weldSymbols");

const FILE = "detail.glb";
const FOREIGN = '<b data-foreign="1">x</b>';

const meta = (weld_type: string) => ({ type: "weld" as const, weld_type, throat: 0.006, symbol_svg: FOREIGN });

/** Loads a model holding one joint with one weld, `w1`, of `weld_type`. */
async function load(weld_type: string): Promise<void> {
  const ext = {
    assembly_guid: "a1",
    design_objects: [
      {
        name: "model",
        object_metadata: { w1: meta(weld_type) },
        connections: [{ name: "j1", weld_names: ["w1"] }],
      },
    ],
  };
  await registerLineageFromExtension({ fileName: FILE, extension: ext, root: null, bufferView: () => null });
  useConnectionGraphStore.getState().register(FILE, ext);
  useJointFocusStore.getState().focus(FILE, "j1");
}

const render = (node: React.ReactElement) => {
  const graph = useConnectionGraphStore.getState();
  setServerState(useConnectionGraphStore, { indexByMember: graph.indexByMember, byFile: graph.byFile });
  setServerState(useJointFocusStore, { joints: useJointFocusStore.getState().joints });
  return renderToStaticMarkup(React.createElement(AdaViewerProvider, null, node));
};

/** Each place that shows a weld's symbol, rendered for a weld of `weld_type`, and the size it draws it at. */
const PLACES: [string, number, (weld_type: string) => Promise<string> | string][] = [
  [
    "a picked weld's Properties",
    18,
    (t) => render(React.createElement(WeldRows, { meta: meta(t), fileName: FILE, weldName: "w1" })),
  ],
  [
    "a joint's weld list in Review",
    16,
    async (t) => {
      await load(t);
      return render(React.createElement(FocusedJoints));
    },
  ],
  [
    "the builder's weld list",
    20,
    (t) => {
      const weld = { ...meta(t), name: "w1", members: ["a", "b"], touches: ["a", "b"] };
      const result = { properties: { welds: [weld] } };
      return render(React.createElement(WeldsList, { result: result as never }));
    },
  ],
];

beforeEach(() => {
  useConnectionGraphStore.getState().clearIndex();
  useJointFocusStore.getState().clear();
  useLineageStore.getState().clear();
  useModelState.setState({ loadedSourceNames: new Set([FILE]) });
});

for (const [place, size, show] of PLACES) {
  test(`${place} draws the weld type's symbol, not markup from the data`, async () => {
    const html = await show("FILLET");
    assert.doesNotMatch(html, /data-foreign/);
    assert.ok(html.includes(weldSymbolSvg("FILLET", { size })!), "the symbol of the weld type");
  });

  test(`${place} shows no symbol for an unknown weld type, only its name`, async () => {
    const html = await show("UNKNOWN_KIND");
    assert.doesNotMatch(html, /data-foreign|<svg/);
    assert.match(html, /w1|Weld · /);
    assert.match(html, /unknown[ _]kind/i);
  });
}
