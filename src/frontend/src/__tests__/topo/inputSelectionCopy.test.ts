// Partition Input / Adjusted solid multi-selection: Shift+C (`pickCopyNames`) and Copy reference
// (`selectionReference`) return all selected solid names when solids are picked in Input or
// Adjusted panes. Synthetic names only.
import assert from "node:assert/strict";
import { describe, it, afterEach } from "node:test";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useTopoSelection } from "@/topo/selectionStore";
import { indexTopo, type TopoModel } from "@/topo/model";
import { pickCopyNames } from "@/utils/clipboard/pickCopyNames";
import { selectionReference } from "@/components/partition/QueryPanel";

const MODEL: TopoModel = {
  schema: "ada.topo@1",
  owner: "part:test",
  origin: "topo-glb",
  build: "abc123",
  units: "m",
  cells: [
    { id: 0, name: "cell:0", volume: 1, centroid: [0, 0, 0], point: [0, 0, 0], positions: new Float32Array(0), faceRanges: [], attrs: { sources: ["PREFIX_plateA"] } },
    { id: 1, name: "cell:1", volume: 1, centroid: [1, 0, 0], point: [1, 0, 0], positions: new Float32Array(0), faceRanges: [], attrs: { sources: ["PREFIX_plateB"] } },
  ],
  faces: [],
  edges: [],
  vertices: [],
};

afterEach(() => {
  usePartitionStore.setState({ index: null, key: null, inputSelection: [], selectedElement: null, compactRefs: false });
  useTopoSelection.setState({ items: [], primary: null });
});

describe("partition input/adjusted solid multi-select copy", () => {
  it("pickCopyNames falls back to partition inputSelection when activeViewport has no selection", () => {
    assert.deepEqual(pickCopyNames(null, [], ["plate_a", "plate_b", "stiffener_1"]), ["plate_a", "plate_b", "stiffener_1"]);
    assert.deepEqual(pickCopyNames(["level_1"], ["mesh_1"], ["plate_a"]), ["level_1"]);
    assert.deepEqual(pickCopyNames(null, ["mesh_1", "mesh_2"], ["plate_a"]), ["mesh_1", "mesh_2"]);
    assert.deepEqual(pickCopyNames(null, [], []), []);
  });

  it("selectionReference copies all selected input/adjusted solid names (full and compact)", () => {
    usePartitionStore.setState({
      index: indexTopo(MODEL),
      key: "feed/test-run",
      inputSelection: ["PREFIX_plateA", "PREFIX_plateB"],
      selectedElement: null,
      compactRefs: false,
    });
    useTopoSelection.setState({
      items: [
        { owner: MODEL.owner, kind: "solid", id: 0 },
        { owner: MODEL.owner, kind: "solid", id: 1 },
      ],
      primary: null,
    });
    assert.equal(selectionReference(), "PREFIX_plateA\nPREFIX_plateB");

    usePartitionStore.setState({ compactRefs: true });
    assert.equal(selectionReference(), "plateA\nplateB");
  });
});
