// The face-by-face crevice check (contactCheck.ts) off the main thread: a run's input bodies can
// take seconds. Bodies in, items out.
import * as Comlink from "comlink";

import { findCrevices, findFaceContacts, type BodySoup, type CreviceOptions, type Joint } from "./contactCheck";

const api = {
  crevices(bodies: BodySoup[], opts: CreviceOptions, pairs: [number, number][] | null, joints: Joint[]) {
    return findCrevices(bodies, opts, pairs ?? undefined, joints);
  },
  faceContacts(bodies: BodySoup[], opts: CreviceOptions) {
    return findFaceContacts(bodies, opts);
  },
};

export type ContactCheckAPI = typeof api;
Comlink.expose(api);
