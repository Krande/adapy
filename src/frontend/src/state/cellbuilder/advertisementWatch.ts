/**
 * Keeps an open model's worker-advertised catalogs current.
 *
 * The engines, blueprints and type pickers are built from what workers advertise, and are
 * fetched when a model opens. One opened while a worker was still starting (or briefly stale)
 * would otherwise keep that moment's lists until it is reopened: no "New structure" for an engine
 * that groups, no blueprint the engine registers. So while a model is open this asks the server
 * for its advertisement revision every {@link ADVERTISEMENT_POLL_MS} -- a short fingerprint that
 * moves only when an advertisement does -- and refetches the catalogs when it differs from the
 * one they were fetched at (`refreshAdvertisedCatalogs`). Not while the page is hidden; not at
 * all against a server that reports no revision.
 */

import {capabilities} from "@/services/capabilities";
import type {CellBuilderGet} from "./state";

/** How often an open model asks whether the advertisements moved. A worker heartbeats every
 *  15 s, so a new advertisement is seen at most a heartbeat and this later. */
export const ADVERTISEMENT_POLL_MS = 5_000;

let timer: ReturnType<typeof setTimeout> | null = null;
/** Bumped by every start and stop, so a tick of an earlier watch never acts for a later one. */
let generation = 0;

function pageHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

/** Watch for the open model (replacing any earlier watch); it ends on its own once no model is. */
export function startAdvertisementWatch(get: CellBuilderGet, intervalMs: number = ADVERTISEMENT_POLL_MS): void {
  stopAdvertisementWatch();
  const mine = generation;
  const current = () => mine === generation && get().active !== null;

  const schedule = () => {
    if (!current()) return;
    timer = setTimeout(() => void tick(), intervalMs);
    // Node's timers keep a process alive (a test that never closes its model); a browser's are numbers.
    (timer as unknown as {unref?: () => void}).unref?.();
  };

  const tick = async () => {
    timer = null;
    if (!current()) return;
    if (!pageHidden()) {
      let revision: string | null;
      try {
        revision = await capabilities.procedural.advertisementRevision();
      } catch {
        schedule(); // a blip: ask again next time
        return;
      }
      if (!current()) return;
      if (revision === null) return; // the server reports none: nothing to watch
      if (revision !== get().advertisementRevision) {
        await get().refreshAdvertisedCatalogs({revision, refresh: true});
      }
    }
    schedule();
  };

  schedule();
}

/** Stop watching (the model closed). */
export function stopAdvertisementWatch(): void {
  generation++;
  if (timer !== null) clearTimeout(timer);
  timer = null;
}
