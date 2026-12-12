import assert from "node:assert/strict";
import { test } from "node:test";
import * as flatbuffers from "flatbuffers";

import { Message } from "@/flatbuffers/wsock/message";
import { CommandType } from "@/flatbuffers/commands/command-type";

// An /api/rpc POST that fails must reject the request() it carried at once. RESTComms posts in the
// background and its send resolves before the response, so the correlator used to learn of nothing
// and the caller waited the whole request timeout for a generic "timed out".

function buildCommand(requestId: string): Uint8Array {
  const builder = new flatbuffers.Builder(256);
  const idOffset = builder.createString(requestId);
  Message.startMessage(builder);
  Message.addInstanceId(builder, 7);
  Message.addCommandType(builder, CommandType.LIST_FILE_OBJECTS);
  Message.addRequestId(builder, idOffset);
  builder.finish(Message.endMessage(builder));
  return builder.asUint8Array();
}

async function restComms(fetchImpl: typeof fetch) {
  // The module graph reads browser globals at import time (sessionStorage in the auth module).
  const store = new Map<string, string>();
  const storage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
    clear: () => store.clear(),
    key: () => null,
    length: 0,
  };
  const g = globalThis as Record<string, unknown>;
  g.sessionStorage ??= storage;
  g.localStorage ??= storage;
  g.window ??= globalThis;
  g.fetch = fetchImpl;
  const { RESTComms } = await import("@/utils/comms/rest_comms");
  const comms = new RESTComms();
  await comms.connect("/api");
  return comms;
}

test("an HTTP error rejects the request with the server's detail, not at the timeout", async () => {
  const comms = await restComms(async () =>
    new Response(JSON.stringify({ detail: "unreadable message (ValueError)" }), {
      status: 400,
      headers: { "Content-Type": "application/json" },
    }),
  );
  const started = Date.now();
  await assert.rejects(
    comms.request((id) => buildCommand(id), { timeoutMs: 10_000 }),
    /HTTP 400: unreadable message \(ValueError\)/,
  );
  assert.ok(Date.now() - started < 5_000, "rejected when the response arrived");
  comms.disconnect?.();
});

test("a network error rejects the request", async () => {
  const comms = await restComms(async () => {
    throw new TypeError("Failed to fetch");
  });
  await assert.rejects(comms.request((id) => buildCommand(id), { timeoutMs: 10_000 }), /Failed to fetch/);
  comms.disconnect?.();
});
