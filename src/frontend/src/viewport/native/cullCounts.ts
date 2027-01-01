// What the stats panel says was drawn when the GPU does the culling (`gpuCulled`, large scenes). The counts are
// then in the GPU's memory and `stats()` has them as 0: each read is a small copy submitted to the GPU that
// answers later. So it is read only from the panel's refresh, one at a time, and not again for a frame whose
// counts are known: an idle view submits nothing.
//
// With GPU timing on, `stats()` carries counts too, but of a frame some frames back, and after a change of scene
// of the scene before. The read wins: it has those of the newest frame submitted.
import type {AdacppStats, WebRendererApi} from "@/viewport/adacpp/types";

/** null: not known yet. */
type Count = number | null;

/** The renderer's counters as the panel shows them. */
export type PanelCounters = Omit<AdacppStats, keyof DrawnCounts> & DrawnCounts;

interface DrawnCounts {
    trianglesDrawn: Count;
    clustersDrawn: Count;
    clustersOccluded: Count;
}

const UNKNOWN: DrawnCounts = {trianglesDrawn: null, clustersDrawn: null, clustersOccluded: null};

export class CullCounts {
    private counts = UNKNOWN;
    /** A read is under way. Outlives `forget`: a panel closed and opened again waits for it too. */
    private reading = false;
    /** The frame `counts` are of (its serial), and the scene it showed. */
    private frame = -1;
    private epoch = -1;
    /** Goes up when what was asked for is no longer wanted: an answer to an older one is dropped. */
    private wanted = 0;

    /** `stats` with the last counts read, after asking for newer ones if there are any. `frame`: the serial of
     *  the last frame drawn; `epoch`: the scene it showed, null while nothing of the present one is drawn. */
    refresh(renderer: Pick<WebRendererApi, "readCullStats">, stats: AdacppStats, frame: number, epoch: number | null): PanelCounters {
        if (!stats.gpuCulled) {
            this.forget();
            return stats;
        }
        if (epoch === null) {
            this.forget();
            return {...stats, ...UNKNOWN};
        }
        if (epoch !== this.epoch) {
            this.forget();
            this.epoch = epoch;
        }
        if (!this.reading && frame !== this.frame) this.read(renderer, frame);
        return {...stats, ...this.counts};
    }

    /** The counts are not shown any more, and an answer still to come is not wanted. */
    forget(): void {
        this.counts = UNKNOWN;
        this.frame = -1;
        this.wanted++;
    }

    private read(renderer: Pick<WebRendererApi, "readCullStats">, frame: number): void {
        const asked = this.wanted;
        this.reading = true;
        // May answer inside the call. A failed read answers as well, and can't be told from one that counted 0.
        renderer.readCullStats((s) => {
            this.reading = false;
            if (asked !== this.wanted) return;
            this.counts = {trianglesDrawn: s.trianglesDrawn, clustersDrawn: s.clustersDrawn, clustersOccluded: s.clustersOccluded};
            this.frame = frame;
        });
    }
}
