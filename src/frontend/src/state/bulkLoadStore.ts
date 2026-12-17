// Whether a bulk load (utils/scene/loadingView.ts `beginBulkLoad`) is running, for the panels.
//
// The session itself lives with the camera code, which imports three.js and is not something a
// panel can subscribe to. A panel that redraws per loaded model -- the Scene tree builds a row
// object for every node of every model each time its data changes -- reads this to do that work
// a few times during a load of many models instead of once per model.
import {create} from "zustand";

export const useBulkLoadStore = create<{active: boolean}>(() => ({active: false}));

export function setBulkLoadActive(active: boolean): void {
    if (useBulkLoadStore.getState().active !== active) useBulkLoadStore.setState({active});
}
