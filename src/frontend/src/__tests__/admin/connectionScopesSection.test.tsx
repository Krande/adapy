// Admin -> Providers, "Connection builder: specs per scope": a pool's dropdown moved from "Every
// scope" to "Only the scopes ticked" is saved as a restriction and stays on it; a ticked scope is
// saved too; a refused save puts the control back and says why.
//
// Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom), with a <select> and
// checkbox that behave like the browser's controlled ones: React writes `selected` / `checked` back
// to what it drew on every render, so a handler that reads the control late reads the old choice.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
type MiniElement = import("../fixtures/miniDom").MiniElement;
type MiniNode = import("../fixtures/miniDom").MiniNode;
await import("../fixtures/panelRealm");

// The browser's select / option / checkbox state, as far as React reads and writes it.
const proto = dom.MiniElement.prototype as unknown as Record<string, unknown>;
const own = new WeakMap<object, Record<string, unknown>>();
const slot = (el: object) => {
  if (!own.has(el)) own.set(el, {});
  return own.get(el)!;
};
const isTag = (el: { nodeName: string }, tag: string) => el.nodeName === tag;
const optionsOf = (el: { childNodes: unknown[] }) =>
  el.childNodes.filter((c) => (c as { nodeName: string }).nodeName === "OPTION") as unknown as Record<string, unknown>[];
Object.defineProperty(proto, "options", {
  configurable: true,
  get(this: { childNodes: unknown[] }) {
    return optionsOf(this);
  },
});
Object.defineProperty(proto, "value", {
  configurable: true,
  get(this: MiniElement) {
    if (isTag(this, "SELECT")) {
      const opts = optionsOf(this);
      return String((opts.find((o) => o.selected) ?? opts[0])?.value ?? "");
    }
    if (isTag(this, "OPTION")) return this.getAttribute("value") ?? this.textContent;
    return String(slot(this).value ?? "");
  },
  set(this: MiniElement, v: unknown) {
    if (isTag(this, "SELECT")) for (const o of optionsOf(this)) o.selected = o.value === String(v);
    else if (isTag(this, "OPTION")) this.setAttribute("value", String(v));
    else slot(this).value = v;
  },
});
for (const p of ["selected", "checked", "defaultSelected", "defaultChecked", "disabled"]) {
  Object.defineProperty(proto, p, {
    configurable: true,
    get(this: object) {
      return !!slot(this)[p];
    },
    set(this: object, v: unknown) {
      slot(this)[p] = !!v;
    },
  });
}

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { viewerApi } = await import("@/services/viewerApi");
const { clashCheckApi } = await import("@/services/api/clashCheck");
const { CONNECTION_SCOPES_KEY } = await import("@/services/connectionScopes");
const ConnectionScopesSection = (await import("@/components/admin/ConnectionScopesSection")).default;

/** The stored setting, as the server keeps it; writes go through `adminSetSetting`. */
let stored: string | null = null;
let refuse: string | null = null;
const writes: string[] = [];
const api = viewerApi as unknown as Record<string, unknown>;
api.getPublicSetting = async (key: string) => (await new Promise((r) => setTimeout(r, 5)), key === CONNECTION_SCOPES_KEY ? stored : null);
api.adminSetSetting = async (key: string, value: string) => {
  if (refuse) throw new Error(refuse);
  assert.equal(key, CONNECTION_SCOPES_KEY);
  writes.push(value);
  stored = value;
};
(clashCheckApi as unknown as Record<string, unknown>).listLiveConnectionCapabilities = async () => new Set(["demo-pool"]);

const rows = [
  { scope: "shared", label: "Shared", hint: "" },
  { scope: "project:p1", label: "P1", hint: "" },
  { scope: "project:p2", label: "P2", hint: "" },
];

type El = MiniElement & Record<string, unknown>;

/** The page's requests answered and what they set drawn. */
const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 30))));

/**
 * Fire a control's onChange as the browser does: the DOM changes first, then React's handler runs,
 * then React draws again (here: the control disabled while it saves), putting a controlled control
 * back to the value its state says -- all before the save's first request has been answered.
 */
async function change(el: El, apply: () => void): Promise<void> {
  const propsKey = Object.keys(el).find((k) => k.startsWith("__reactProps$"))!;
  apply();
  act(() => {
    (el[propsKey] as { onChange: (e: unknown) => void }).onChange({ target: el, currentTarget: el });
  });
  await settle();
}

const select = () => dom.miniDocument.querySelector(`[aria-label="Scopes offering demo-pool's connection specs"]`) as El;
const boxes = (): El[] => {
  const out: El[] = [];
  const walk = (n: MiniNode) => {
    for (const c of n.childNodes) {
      if (c.nodeName === "INPUT") out.push(c as El);
      walk(c);
    }
  };
  walk(dom.miniDocument.body);
  return out;
};

async function mount() {
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () => root.render(React.createElement(ConnectionScopesSection, { rows })));
  await settle();
  return root;
}

test("restricting a pool and ticking a project are saved, and the dropdown stays on the restriction", async () => {
  stored = null;
  writes.length = 0;
  const root = await mount();
  try {
    assert.equal(select().value, "all", "unrestricted: every scope");
    assert.equal(boxes().length, 0);

    const sel = select();
    await change(sel, () => (sel.value = "some"));
    assert.deepEqual(JSON.parse(stored!), { "demo-pool": [] }, "the restriction is saved");
    assert.equal(select().value, "some", "the dropdown does not fall back to Every scope");
    assert.equal(boxes().length, 3, "the scopes to tick are shown");

    const p1 = boxes()[1];
    await change(p1, () => (p1.checked = true));
    assert.deepEqual(JSON.parse(stored!), { "demo-pool": ["project:p1"] }, "the ticked project is saved");
    assert.equal(boxes()[1].checked, true);
    assert.equal(select().value, "some");
  } finally {
    await act(async () => root.unmount());
  }

  // Opened again: drawn from the stored value.
  const again = await mount();
  try {
    assert.equal(select().value, "some");
    assert.deepEqual(
      boxes().map((b) => b.checked),
      [false, true, false],
    );
    const sel = select();
    await change(sel, () => (sel.value = "all"));
    assert.deepEqual(JSON.parse(stored!), {}, "back to every scope");
    assert.equal(select().value, "all");
  } finally {
    await act(async () => again.unmount());
  }
});

test("a refused save puts the dropdown back and says why", async () => {
  stored = null;
  refuse = "adminSetSetting: 403";
  const root = await mount();
  try {
    const sel = select();
    await change(sel, () => (sel.value = "some"));
    assert.equal(stored, null);
    assert.equal(select().value, "all");
    assert.match(dom.miniDocument.body.textContent, /adminSetSetting: 403/);
  } finally {
    refuse = null;
    await act(async () => root.unmount());
  }
});
