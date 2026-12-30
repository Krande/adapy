// A late part (`utils/latePart`): one that was loaded before it is drawn shows no Suspense fallback,
// which `React.lazy` does even then; one that was not, or that failed to load, behaves as `React.lazy`.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { latePart, loadedPart } = await import("@/utils/latePart");

const Hello = ({ name }: { name: string }) => React.createElement("p", null, `hello ${name}`);
const text = (n: { nodeType: number; nodeValue: string | null; childNodes: unknown[] }): string =>
  n.nodeType === 3 ? (n.nodeValue ?? "") : (n.childNodes as (typeof n)[]).map(text).join("");

class Boundary extends React.Component<{ children: React.ReactNode }, { message: string | null }> {
  state = { message: null as string | null };
  static getDerivedStateFromError(e: Error) {
    return { message: e.message };
  }
  render() {
    return this.state.message ? `failed: ${this.state.message}` : this.props.children;
  }
}

/** Mounts `C` in a boundary; says how often the fallback was drawn. */
async function mount(C: React.ComponentType<{ name: string }>) {
  let fallbacks = 0;
  const Fallback = () => {
    fallbacks++;
    return null;
  };
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  const draw = (name: string) =>
    act(async () =>
      root.render(
        React.createElement(
          Boundary,
          null,
          React.createElement(React.Suspense, { fallback: React.createElement(Fallback) }, React.createElement(C, { name })),
        ),
      ),
    );
  await draw("a");
  return { draw, text: () => text(el), fallbacks: () => fallbacks, unmount: () => act(async () => root.unmount()) };
}

test("a part loaded before it is drawn shows no fallback, and React.lazy with the same loaded module does", async () => {
  const module = Promise.resolve({ default: Hello });
  const part = latePart(() => module);
  assert.equal(part.isLoaded(), false);
  await part.load();
  assert.equal(part.isLoaded(), true);
  const early = await mount(part);
  assert.equal(early.text(), "hello a");
  assert.equal(early.fallbacks(), 0);
  await early.unmount();

  await module;
  const lazy = await mount(React.lazy(() => module));
  assert.equal(lazy.text(), "hello a");
  assert.ok(lazy.fallbacks() > 0, "what the part is for: React.lazy suspends although its module is there");
  await lazy.unmount();
});

test("a part that is not loaded suspends once, keeps its state after, and is drawn at once the next time", async () => {
  let loads = 0;
  let mounts = 0;
  const Counted = (p: { name: string }) => {
    React.useEffect(() => void mounts++, []);
    return React.createElement(Hello, p);
  };
  const part = latePart(async () => {
    loads++;
    return { default: Counted };
  });
  const first = await mount(part);
  assert.ok(first.fallbacks() > 0);
  assert.equal(first.text(), "hello a");
  await first.draw("b");
  assert.equal(first.text(), "hello b");
  assert.equal(mounts, 1, "drawing it again does not remount it");
  const second = await mount(part);
  assert.equal(second.fallbacks(), 0);
  assert.equal(loads, 1);
  await first.unmount();
  await second.unmount();
});

test("a module that fails to load throws its error where the part is drawn, loaded early or not", async () => {
  const { error } = console;
  console.error = () => {};
  try {
    const rejects = () => Promise.reject(new Error("no such file"));
    const throws = () => {
      throw new Error("no such file");
    };
    for (const [early, load] of [[true, rejects], [false, rejects], [true, throws], [false, throws]] as const) {
      const part = latePart<{ name: string }>(load);
      if (early) await assert.rejects(part.load(), /no such file/);
      assert.equal(part.isLoaded(), false);
      const page = await mount(part);
      assert.equal(page.text(), "failed: no such file");
      await page.unmount();
    }
  } finally {
    console.error = error;
  }
});

test("a component that is there already needs no load", async () => {
  const part = latePart(loadedPart(Hello));
  assert.equal(part.isLoaded(), true);
  const page = await mount(part);
  assert.equal(page.fallbacks(), 0);
  assert.equal(page.text(), "hello a");
  assert.equal((await loadedPart(Hello)()).default, Hello, "and it is a loader for whoever wants one");
  await page.unmount();
});
