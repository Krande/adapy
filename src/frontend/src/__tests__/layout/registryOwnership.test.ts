// A command, a viewport HUD or a job finisher stays with the owner that registered it: another
// plugin using the same id (or job kind) is refused, while the owner itself may register again.
import assert from "node:assert/strict";
import { test } from "node:test";

// The job tracker reaches modules that read the browser's storage at load: stub it first.
const memory = new Map<string, string>();
const storage = {
  getItem: (k: string): string | null => memory.get(k) ?? null,
  setItem: (k: string, v: string): void => void memory.set(k, String(v)),
  removeItem: (k: string): void => void memory.delete(k),
  clear: (): void => memory.clear(),
  key: (): string | null => null,
  get length(): number {
    return memory.size;
  },
};
Object.assign(globalThis, { sessionStorage: storage, localStorage: storage });

const { getCommand, registerCommand, unregisterCommand } = await import("@/layout/commands");
const { overlaysAt, registerViewportOverlay, resetViewportOverlays } = await import("@/layout/viewportOverlays");
const { registerJobFinisher } = await import("@/services/jobTracking");

function quietly<T>(run: () => T): { value: T; warned: number } {
  const warn = console.warn;
  let warned = 0;
  console.warn = () => void warned++;
  try {
    return { value: run(), warned };
  } finally {
    console.warn = warn;
  }
}

test("another owner cannot replace a command; its own owner can", () => {
  const run = () => {};
  registerCommand({ id: "t:cmd", label: "Mine", run }, "core");
  const taken = quietly(() => registerCommand({ id: "t:cmd", label: "Theirs", run }, "plugin-x"));
  assert.equal(taken.value, false);
  assert.equal(taken.warned, 1);
  assert.equal(getCommand("t:cmd")?.label, "Mine");
  assert.equal(getCommand("t:cmd")?.owner, "core");
  assert.equal(registerCommand({ id: "t:cmd", label: "Mine again", run }, "core"), true);
  assert.equal(getCommand("t:cmd")?.label, "Mine again");
  unregisterCommand("t:cmd");
});

test("another owner cannot replace a viewport HUD; its own owner can", () => {
  resetViewportOverlays();
  registerViewportOverlay({ id: "t:hud", anchor: "top-left", render: () => "a" }, "plugin-a");
  const taken = quietly(() => registerViewportOverlay({ id: "t:hud", anchor: "top-right", render: () => "b" }, "plugin-b"));
  assert.equal(taken.value, false);
  assert.deepEqual(overlaysAt("top-left").map((o) => o.owner), ["plugin-a"]);
  assert.deepEqual(overlaysAt("top-right"), []);
  assert.equal(registerViewportOverlay({ id: "t:hud", anchor: "bottom-left", render: () => "a" }, "plugin-a"), true);
  assert.deepEqual(overlaysAt("bottom-left").map((o) => o.id), ["t:hud"]);
  resetViewportOverlays();
});

test("a job kind's finisher stays with its first owner", () => {
  const mine = async () => ({});
  const theirs = async () => ({});
  assert.equal(registerJobFinisher("t-kind", mine, "plugin-a"), true);
  assert.equal(quietly(() => registerJobFinisher("t-kind", theirs, "plugin-b")).value, false);
  assert.equal(quietly(() => registerJobFinisher("t-kind", theirs)).value, false);
  assert.equal(registerJobFinisher("t-kind", theirs, "plugin-a"), true);
});

test("an ownerless finisher is replaced by nothing", () => {
  const first = async () => ({});
  assert.equal(registerJobFinisher("t-unowned", first), true);
  assert.equal(quietly(() => registerJobFinisher("t-unowned", async () => ({}))).value, false);
  assert.equal(quietly(() => registerJobFinisher("t-unowned", async () => ({}), "plugin-x")).value, false);
});
