// Value suggestions for one attribute key, a page at a time.
//
// The server pages a key's values (most frequent first) from its stored histograms: 50 per page,
// a cursor to the next. Nothing here ever holds every value. `ValuePager` is the client side:
//
//   * opening the dropdown loads page 1; scrolling near the end of what is loaded asks for the
//     next page (`maybeLoadMore`), one request at a time;
//   * typing sends the prefix to the server -- debounced, the superseded request aborted -- and
//     starts the list again from page 1;
//   * a key the server answers in `search` mode (names, ids, keys too varied to list) is never
//     listed without a prefix: the dropdown says "type to search" instead.
//
// It is plain state with a subscribe(), so it is tested without a DOM; `ValueCombobox` renders it.

import type { SearchValueCount, SearchValueList, SearchValueMode } from "@/services/api/attributeSearch";

/** Values per page. */
export const PAGE_SIZE = 50;
/** The next page is asked for once the last visible row is this close to the end of the list. */
export const LOAD_MORE_WITHIN = 10;
/** How long typing must pause before the prefix goes to the server. */
export const TYPE_DEBOUNCE_MS = 250;

/** Fetch one page: `prefix` ("" for none), after `cursor` (null: the first page). */
export type FetchValuePage = (q: { prefix: string; cursor: string | null }, signal: AbortSignal) => Promise<SearchValueList>;

/** Run `fn` after `ms`; returns its cancel. Injectable, so tests drive time. */
export type Schedule = (fn: () => void, ms: number) => () => void;

const realSchedule: Schedule = (fn, ms) => {
  const t = setTimeout(fn, ms);
  return () => clearTimeout(t);
};

export interface ValuePagerState {
  /** What the list below is for. */
  prefix: string;
  items: readonly SearchValueCount[];
  /** A request is in flight (or waiting out the typing debounce). */
  loading: boolean;
  error: string | null;
  /** The key's mode, once the server has said it (it is per key: kept across prefixes). */
  mode: SearchValueMode | null;
  nextCursor: string | null;
  /** At least one page of this prefix has landed (an empty list is then "no matches"). */
  loaded: boolean;
  complete: boolean;
  truncated: boolean;
  partial: boolean;
}

/** Nothing asked yet -- also what a value box without a key shows. */
export const EMPTY_PAGER_STATE: ValuePagerState = {
  prefix: "",
  items: [],
  loading: false,
  error: null,
  mode: null,
  nextCursor: null,
  loaded: false,
  complete: false,
  truncated: false,
  partial: false,
};

function isAbort(e: unknown): boolean {
  return typeof e === "object" && e !== null && (e as { name?: string }).name === "AbortError";
}

/** Pages of one key's values for one dropdown. One request at a time; a newer one aborts it. */
export class ValuePager {
  private s: ValuePagerState = EMPTY_PAGER_STATE;
  private listeners = new Set<() => void>();
  private ctl: AbortController | null = null;
  private cancelTimer: (() => void) | null = null;
  private opened = false;
  private disposed = false;

  constructor(
    private readonly fetchPage: FetchValuePage,
    private readonly schedule: Schedule = realSchedule,
    private readonly debounceMs: number = TYPE_DEBOUNCE_MS,
  ) {}

  get state(): ValuePagerState {
    return this.s;
  }

  /** For `useSyncExternalStore`. */
  subscribe = (fn: () => void): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  getSnapshot = (): ValuePagerState => this.s;

  private set(patch: Partial<ValuePagerState>): void {
    this.s = { ...this.s, ...patch };
    for (const fn of this.listeners) fn();
  }

  /** Whether the current prefix is to be fetched at all: never a search-mode key's bare list. */
  private wanted(): boolean {
    return !(this.s.mode === "search" && !this.s.prefix);
  }

  /** The dropdown opened: page 1 of the current prefix, unless it is loaded or on its way. */
  open(): void {
    this.opened = true;
    if (this.s.loaded || this.s.loading || this.disposed) return;
    if (this.wanted()) this.fetchFirst();
  }

  /** The dropdown closed: what was loaded stays for the next open. */
  close(): void {
    this.opened = false;
  }

  /** The typed prefix changed: the list starts again, from the server, once typing pauses. */
  setPrefix(prefix: string): void {
    if (prefix === this.s.prefix || this.disposed) return;
    this.abort();
    this.s = { ...this.s, prefix, items: [], nextCursor: null, loaded: false, error: null, loading: false,
               complete: false, truncated: false, partial: false };  // prettier-ignore
    if (!this.opened || !this.wanted()) {
      this.set({});
      return;
    }
    this.set({ loading: true });
    this.cancelTimer = this.schedule(() => {
      this.cancelTimer = null;
      this.fetchFirst();
    }, this.debounceMs);
  }

  /** The next page, when there is one and nothing is in flight. */
  loadMore(): void {
    if (this.disposed || this.s.loading || !this.s.loaded || !this.s.nextCursor) return;
    void this.fetch(this.s.nextCursor);
  }

  /** Called with the last row the list shows: near the end of what is loaded, the next page. */
  maybeLoadMore(lastVisibleIndex: number): void {
    if (lastVisibleIndex >= this.s.items.length - LOAD_MORE_WITHIN) this.loadMore();
  }

  /** Stop everything: the dropdown is gone (its key, scope or partition changed). */
  dispose(): void {
    this.disposed = true;
    this.abort();
    this.listeners.clear();
  }

  private abort(): void {
    this.cancelTimer?.();
    this.cancelTimer = null;
    this.ctl?.abort();
    this.ctl = null;
  }

  private fetchFirst(): void {
    void this.fetch(null);
  }

  private async fetch(cursor: string | null): Promise<void> {
    this.abort();
    const ctl = new AbortController();
    this.ctl = ctl;
    const prefix = this.s.prefix;
    this.set({ loading: true, error: null });
    try {
      const page = await this.fetchPage({ prefix, cursor }, ctl.signal);
      if (ctl.signal.aborted || this.disposed) return;
      this.ctl = null;
      this.set({
        items: cursor ? [...this.s.items, ...page.values] : page.values,
        nextCursor: page.next_cursor,
        mode: page.mode,
        loaded: true,
        loading: false,
        complete: page.complete,
        truncated: page.truncated,
        partial: this.s.partial && cursor !== null ? true : page.partial,
      });
    } catch (e) {
      if (ctl.signal.aborted || this.disposed || isAbort(e)) return;
      this.ctl = null;
      // Suggestions only: the search still runs. Say so instead of staying silent.
      this.set({ loading: false, error: e instanceof Error ? e.message : String(e) });
    }
  }
}

/** The highlighted row after an arrow key: -1 is the input itself; the ends do not wrap. */
export function moveActive(active: number, delta: number, count: number): number {
  if (count <= 0) return -1;
  if (active < 0) return delta > 0 ? Math.min(count - 1, delta - 1) : -1;
  const next = active + delta;
  if (next < 0) return active === 0 ? -1 : 0;
  return Math.min(count - 1, next);
}

/** A short note beside the value box: why suggestions may be missing some values. */
export function suggestionNote(s: Pick<ValuePagerState, "partial" | "truncated" | "complete"> | null): string | null {
  if (!s) return null;
  if (s.partial) return "suggestions sampled: some large collections were not read in time";
  if (s.truncated && !s.complete) return "suggestions show the commonest values";
  return null;
}

/** What the dropdown says instead of (or after) its rows, or null. */
export function dropdownNotice(s: ValuePagerState): { kind: "type" | "empty" | "error" | "loading"; text: string } | null {
  if (s.error) return { kind: "error", text: `Suggestions unavailable: ${s.error}` };
  if (s.mode === "search" && !s.prefix) return { kind: "type", text: "Too many values to list -- type to search" };
  if (!s.loaded) return s.loading ? { kind: "loading", text: "Loading…" } : null;
  if (!s.items.length && !s.loading) return { kind: "empty", text: s.prefix ? `No value starts with “${s.prefix}”` : "No values" };
  return null;
}
