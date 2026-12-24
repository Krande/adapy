// What a dialog's test needs beyond `./miniDom`: focus, lists of selectors, and calling an element's
// React handler as the browser would (miniDom fires no events itself).

import { act } from "react";

import { miniDocument, MiniElement } from "./miniDom";

const proto = MiniElement.prototype;

/** An attribute, or the property React sets on an input in its place. */
const attr = (el: MiniElement, k: string): string | null => {
  const own = el.getAttribute(k);
  if (own !== null || !["type", "name", "value"].includes(k)) return own;
  const v = (el as unknown as Record<string, unknown>)[k];
  return v === undefined ? null : String(v);
};

/** One selector: a tag with `[attr]`, `[attr="v"]` and `:not([attr="v"])` parts. */
const matches = (el: MiniElement, sel: string): boolean => {
  const tag = /^[a-z]+/.exec(sel)?.[0];
  if (tag && el.tagName !== tag.toUpperCase()) return false;
  return [...sel.matchAll(/(:not\()?\[([a-z-]+)(?:=['"]([^'"]*)['"])?\]/g)].every(([, not, name, value]) => {
    const got = attr(el, name);
    const has = got !== null && (value === undefined || got === value);
    return not ? !has : has;
  });
};
proto.querySelectorAll = function (this: MiniElement, list: string): MiniElement[] {
  const out: MiniElement[] = [];
  const walk = (n: { childNodes: unknown[] }) => {
    for (const c of n.childNodes) {
      if (!(c instanceof MiniElement)) continue;
      if (list.split(", ").some((s) => matches(c, s))) out.push(c);
      walk(c);
    }
  };
  walk(this);
  return out;
};
proto.focus = function (this: MiniElement) {
  miniDocument.activeElement = this;
};

type Handlers = Record<string, ((e: unknown) => unknown) | undefined>;

export function handlers(el: MiniElement): Handlers {
  const key = Object.keys(el).find((k) => k.startsWith("__reactProps$"));
  if (!key) throw new Error(`no React element: ${el.tagName}`);
  return (el as unknown as Record<string, Handlers>)[key];
}

/** Let effects, promises and short timers run. */
export const settle = (ms = 0) =>
  act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, i ? 0 : ms));
  });

/** Call `el`'s handler `name`; the event, to see what was prevented or stopped. */
export async function fire(el: MiniElement, name: string, event: Record<string, unknown> = {}) {
  const e = {
    target: el,
    currentTarget: el,
    prevented: false,
    stopped: false,
    ...event,
    preventDefault: () => void (e.prevented = true),
    stopPropagation: () => void (e.stopped = true),
  };
  await act(async () => void handlers(el)[name]?.(e));
  await settle();
  return e;
}
