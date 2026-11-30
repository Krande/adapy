// An FEA load still running when the scene is emptied under it (the source unchecked in Storage,
// Remove all, a scope switch) stops: a bake ships the mesh first and then manifests for minutes,
// and each of those used to open the result again on the empty scene.
import assert from "node:assert/strict";
import {test} from "node:test";

import type {FeaCapability} from "@/services/capabilities/types";
import type {FeaManifest} from "@/services/viewerApi";
import {useConversionStore} from "@/state/conversionStore";
import {abortFeaLoads, feaLoadsInFlight} from "@/utils/scene/fea/streaming/inFlightLoads";
import {loadFeaWithDefaults} from "@/utils/scene/fea/streaming/loadWithDefaults";
import type {LoadFeaStreamingArgs} from "@/utils/scene/fea/streaming/types";

const manifest = (preliminary: boolean): FeaManifest =>
    ({version: 1, preliminary, mesh: {url: "fea.mesh.glb"}, fields: []}) as unknown as FeaManifest;

/** A transport whose manifest request is a running bake: one preliminary manifest, then nothing
 *  until it is aborted -- or `finish` is called, which hands over the final manifest. */
function bakingTransport() {
    let finish: (() => void) | null = null;
    const fea = {
        transport: "test",
        supports: () => true,
        fieldFetchers: () => ({fetcher: async () => new ArrayBuffer(0), rangeFetcher: async () => ({buf: new ArrayBuffer(0)}), cacheKey: "k"}),
        fetchManifest: async (_scope: string, _name: string, opts: {signal?: AbortSignal; onPartial?: (m: FeaManifest) => Promise<void> | void}) => {
            await opts.onPartial?.(manifest(true));
            await new Promise<void>((resolve, reject) => {
                const aborted = () => reject(new DOMException("aborted", "AbortError"));
                // As the manifest poll does: an abort before this point is seen too.
                if (opts.signal?.aborted) return aborted();
                finish = resolve;
                opts.signal?.addEventListener("abort", aborted);
            });
            // A manifest that lands after an abort is what used to redraw the result.
            await opts.onPartial?.(manifest(true));
            return manifest(false);
        },
    } as unknown as FeaCapability;
    return {fea, waiting: () => finish !== null, finish: () => finish?.()};
}

test("emptying the scene stops a running FEA load: nothing it receives afterwards is drawn", async () => {
    const loads: LoadFeaStreamingArgs[] = [];
    const {fea} = bakingTransport();
    const running = loadFeaWithDefaults(async (args) => void loads.push(args), "deck.sin", fea);
    // The mesh-first manifest is drawn while the bake runs.
    for (let i = 0; i < 50 && loads.length === 0; i++) await new Promise((r) => setTimeout(r, 1));
    assert.equal(loads.length, 1);
    assert.equal(feaLoadsInFlight(), 1);
    assert.ok(useConversionStore.getState().jobs["deck.sin::fea"], "its toast row");

    abortFeaLoads();
    await running;
    assert.equal(loads.length, 1, "nothing more drawn after the scene was emptied");
    assert.equal(feaLoadsInFlight(), 0);
    assert.equal(useConversionStore.getState().jobs["deck.sin::fea"], undefined, "its toast row went with it");
});

test("a load that finished is no longer tracked", async () => {
    const loads: LoadFeaStreamingArgs[] = [];
    const t = bakingTransport();
    const running = loadFeaWithDefaults(async (args) => void loads.push(args), "done.sin", t.fea);
    for (let i = 0; i < 50 && !t.waiting(); i++) await new Promise((r) => setTimeout(r, 1));
    t.finish();
    await running;
    assert.equal(feaLoadsInFlight(), 0);
    assert.ok(loads.length >= 2, "the final manifest drawn");
});

