// The markers of the two centres of gravity: where the scene has them, moved with the numbers, and gone
// with them. A drag makes no new label image.
import assert from "node:assert/strict";
import {test} from "node:test";

import "../fixtures/panelRealm";
import type {SectionMassResult} from "@/state/sectionMassStore";
import type {Vec3} from "@/utils/scene/massTakeoff";
import type {Billboard} from "@/viewport/api/billboards";
import type {OverlayHandle} from "@/viewport/api/overlayManager";

const {setSceneOffset} = await import("@/state/sceneFrameStore");
const {useSectionMassStore} = await import("@/state/sectionMassStore");
const {textLabelImage} = await import("@/viewport/api/overlayManager");
const {drawSectionMassMarkers} = await import("@/utils/scene/sectionMassMarkers");

const result = (above: Vec3 | null, below: Vec3 | null, upper: Vec3 = [0, 0, 1]) => ({upper, sides: {above: {totalCog: above}, below: {totalCog: below}}}) as unknown as SectionMassResult;

test("a marker for each side with a mass, moved by the scene's offset, with one label image each however far it is dragged", () => {
    const points = new Map<number, number[]>(), labels = new Map<number, Billboard>();
    const images = new Set<string>();
    let next = 0;
    const noted = (b: Billboard) => (assert.ok(!b.clipped, "the side cut away keeps its marker"), images.add(b.image.key), b);
    const handle = {
        lines: () => ({
            addPoints: (p: {positions: Float32Array; onTop?: boolean; clipped?: boolean}) => (assert.ok(p.onTop && !p.clipped), points.set(++next, [...p.positions]), next),
            setPositions: (n: number, p: Float32Array) => void points.set(n, [...p]),
            remove: (n: number) => void points.delete(n),
        }),
        labels: () => ({
            add: (b: Billboard) => (labels.set(++next, noted(b)), next),
            update: (n: number, b: Billboard) => void labels.set(n, noted(b)),
            remove: (n: number) => void labels.delete(n),
        }),
    } as unknown as OverlayHandle;
    setSceneOffset([100, 0, 0]);
    let stop = drawSectionMassMarkers(handle)!;
    assert.equal(points.size, 0);
    for (let z = 0; z < 5; z++) useSectionMassStore.setState({result: result([1, 2, z + 10], [1, 2, z])});
    assert.deepEqual([...points.values()], [[101, 2, 14], [101, 2, 4]]);
    assert.deepEqual([...labels.values()].map((b) => b.position), [[101, 2, 14], [101, 2, 4]]);
    assert.equal(images.size, 2);
    const names = () => [...labels.values()].map((b) => b.image.key);
    for (const [upper, words] of [[[0, 0, 1], ["COG above", "COG below"]], [[0, 1, 0], ["COG over", "COG under"]], [[0.6, 0, 0.8], ["COG upper", "COG lower"]]] as [Vec3, string[]][]) {
        useSectionMassStore.setState({result: result([1, 2, 3], [1, 2, 0], upper)});
        assert.deepEqual(names(), words.map((w) => textLabelImage(w).key));
    }
    stop();
    assert.deepEqual([points.size, labels.size], [0, 0], "drawn again on the same layers, the old ones are gone");
    stop = drawSectionMassMarkers(handle)!;
    assert.deepEqual([points.size, labels.size], [2, 2]);
    useSectionMassStore.setState({result: result([1, 2, 3], null)});
    assert.deepEqual([points.size, labels.size], [1, 1]);
    useSectionMassStore.setState({result: null});
    assert.deepEqual([points.size, labels.size], [0, 0]);
    stop();
    setSceneOffset(null);
});
