// Value suggestions for one attribute key, without a request per keystroke.
//
// The first lookup of a key asks for its whole list (no prefix, the server's maximum). When the
// server says that list is `complete` -- every value of the key, fewer than the limit -- every
// prefix after that is filtered here and the server is never asked again for that key. Only a key
// whose list is not complete (a high-cardinality key: its partitions keep their top values, or are
// sampled within a time budget) asks per prefix, debounced by the caller.

import type { SearchValueCount, SearchValueList } from "@/services/api/attributeSearch";

/** What the first lookup of a key asks for: its whole list, as far as the server will give. */
export const WHOLE_LIST_LIMIT = 1000;
/** How many suggestions are shown. */
export const SHOWN = 50;

/** A key's lookups are cached per (scope, partition filter, key). */
export function valueCacheKey(scope: string, partition: { provider?: string; collection?: string }, key: string): string {
  return JSON.stringify([scope, partition.provider ?? null, partition.collection ?? null, key]);
}

const text = (v: SearchValueCount["value"]) => (typeof v === "string" ? v : JSON.stringify(v));

/** The values of a complete list that start with `prefix` (case-sensitive, as the server's
 *  `LIKE 'prefix%'`), most frequent first, at most `limit`. */
export function filterByPrefix(list: readonly SearchValueCount[], prefix: string, limit = SHOWN): SearchValueCount[] {
  const out = prefix ? list.filter((v) => text(v.value).startsWith(prefix)) : [...list];
  return out.slice(0, limit);
}

/** Whether a prefix needs the server: the key's whole list is not known to be complete. */
export function needsServer(whole: SearchValueList | undefined, prefix: string): boolean {
  if (!whole) return true;
  if (whole.complete) return false;
  return prefix.length > 0;
}

/** A short note under the value box: why suggestions may be missing some values. */
export function suggestionNote(list: SearchValueList | null): string | null {
  if (!list) return null;
  if (list.partial) return "suggestions sampled: some large collections were not read in time";
  if (list.truncated) return "suggestions show the commonest values";
  return null;
}
