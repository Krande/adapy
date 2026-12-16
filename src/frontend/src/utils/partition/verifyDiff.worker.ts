// Off-main-thread Web Worker for Partition mode "Verify" volume-diff & surface deviation checks
// (`verifyDiff.ts`). Transfers output typed arrays back to the main thread with zero copy.

import * as Comlink from "comlink";

import { computeVerifyDiff, type VerifyDiffData, type VerifyDiffInput } from "./verifyDiff";

const api = {
  compute(input: VerifyDiffInput): VerifyDiffData {
    const data = computeVerifyDiff(input);
    const buffers: Transferable[] = [
      data.origPositions.buffer,
      data.origDist.buffer,
      data.origSign.buffer,
      data.origBodyIdx.buffer,
      data.meshPositions.buffer,
      data.meshDist.buffer,
      data.meshSign.buffer,
    ];
    return Comlink.transfer(data, buffers);
  },
};

export type VerifyDiffWorkerAPI = typeof api;
Comlink.expose(api);
