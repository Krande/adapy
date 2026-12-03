// A browser-built procedural compile stores itself on the server in the background, as the
// model's ONE stored compile (services/conversion/compiledUpload.ts): uploaded with the ticket
// asked for when the compile started, to the same key every compile of the model overwrites,
// retried on a server failure and given up quietly on 401/403/409.
import {test} from "node:test";
import assert from "node:assert/strict";

import {ApiError} from "@/services/api/client";
import type {ProceduralCompiledTicket} from "@/services/api/procedural";
import {scheduleCompiledUpload, type CompiledStoreApi} from "@/services/conversion/compiledUpload";

const KEY = "_procedural/m1/compiled.glb";

function ticket(issuedAt: number, over: Partial<ProceduralCompiledTicket> = {}): ProceduralCompiledTicket {
  return {
    key: KEY,
    lod: "sim",
    engine: null,
    revision: 2,
    doc_hash: "0123456789abcdef",
    committed: true,
    issued_at: issuedAt,
    fingerprint: "f",
    ...over,
  };
}

/** A server keeping one object per key, refusing a ticket older than the stored one (409). */
function fakeServer(fail: (n: number) => ApiError | null = () => null) {
  const objects = new Map<string, {bytes: Uint8Array; issuedAt: number}>();
  const calls: ProceduralCompiledTicket[] = [];
  const api: CompiledStoreApi = {
    async storeCompiled(_scope, _modelId, bytes, t) {
      calls.push(t);
      const err = fail(calls.length);
      if (err) throw err;
      const stored = objects.get(t.key);
      if (stored && stored.issuedAt > t.issued_at) throw new ApiError("storeCompiled", 409, "newer stored");
      objects.set(t.key, {bytes, issuedAt: t.issued_at});
      return {key: t.key, current: t.committed};
    },
  };
  return {api, objects, calls};
}

const quiet = {sleep: async () => {}, log: () => {}};
const bytes = (n: number) => new Uint8Array([0x67, 0x6c, 0x54, 0x46, n]);

test("a browser compile is stored under the model's one key with its ticket", async () => {
  const s = fakeServer();
  const res = await scheduleCompiledUpload(
    {scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: Promise.resolve(ticket(10))},
    {api: s.api, ...quiet},
  );
  assert.deepEqual(res, {outcome: "uploaded", key: KEY});
  assert.equal(s.calls.length, 1);
  assert.equal(s.calls[0].issued_at, 10);
  assert.deepEqual([...s.objects.keys()], [KEY]);
});

test("a second compile overwrites the stored one rather than adding another", async () => {
  const s = fakeServer();
  await scheduleCompiledUpload({scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: ticket(10)}, {api: s.api, ...quiet});
  await scheduleCompiledUpload({scope: "shared", modelId: "m1", label: "M", bytes: bytes(2), ticket: ticket(20)}, {api: s.api, ...quiet});
  assert.equal(s.objects.size, 1);
  assert.equal(s.objects.get(KEY)?.bytes[4], 2);
});

test("uploads of one model run one at a time, and an older compile finishing late is refused quietly", async () => {
  const s = fakeServer();
  const logs: string[] = [];
  let release!: (t: ProceduralCompiledTicket) => void;
  const slowTicket = new Promise<ProceduralCompiledTicket>((r) => (release = r));
  // The newer compile's upload is scheduled first and runs; the older compile's ticket
  // (asked for earlier, t=5) only resolves afterwards and is refused by the server.
  const newer = scheduleCompiledUpload({scope: "shared", modelId: "m1", label: "M", bytes: bytes(2), ticket: ticket(20)}, {api: s.api, ...quiet});
  const older = scheduleCompiledUpload(
    {scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: slowTicket},
    {api: s.api, sleep: async () => {}, log: (m) => logs.push(m)},
  );
  assert.deepEqual(await newer, {outcome: "uploaded", key: KEY});
  release(ticket(5));
  assert.deepEqual(await older, {outcome: "skipped", key: null});
  assert.equal(s.objects.get(KEY)?.bytes[4], 2, "the newer compile stays stored");
  assert.equal(s.calls.length, 2, "409 is not retried");
  assert.match(logs.join("\n"), /not stored on the server \(a newer compile of the model is already stored\)/);
});

test("403 is skipped quietly, without retrying", async () => {
  const s = fakeServer(() => new ApiError("storeCompiled", 403, "forbidden"));
  const logs: string[] = [];
  const res = await scheduleCompiledUpload(
    {scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: ticket(10)},
    {api: s.api, sleep: async () => {}, log: (m) => logs.push(m)},
  );
  assert.deepEqual(res, {outcome: "skipped", key: null});
  assert.equal(s.calls.length, 1);
  assert.equal(logs.length, 1);
  assert.match(logs[0], /no write access to this scope/);
});

test("a server failure is retried with backoff", async () => {
  const s = fakeServer((n) => (n < 3 ? new ApiError("storeCompiled", 503, "busy") : null));
  const waits: number[] = [];
  const res = await scheduleCompiledUpload(
    {scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: ticket(10)},
    {api: s.api, sleep: async (ms) => void waits.push(ms), log: () => {}},
  );
  assert.deepEqual(res, {outcome: "uploaded", key: KEY});
  assert.deepEqual(waits, [2000, 4000]);
});

test("no ticket (no server store, or the ask failed): nothing is uploaded", async () => {
  const s = fakeServer();
  for (const t of [null, Promise.resolve(null), Promise.reject(new Error("offline"))]) {
    const res = await scheduleCompiledUpload({scope: "shared", modelId: "m1", label: "M", bytes: bytes(1), ticket: t}, {api: s.api, ...quiet});
    assert.deepEqual(res, {outcome: "no-ticket", key: null});
  }
  assert.equal(s.calls.length, 0);
});
