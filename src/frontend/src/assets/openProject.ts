// "Load project models": which published models opening a project loads, and from which provider.
//
// A PROJECT is a collection of the Sources tab (its collection picker), in the active scope. One
// collection may be fed by several providers -- the same structure drawn by each, side by side.
// Opening it loads ONE provider's geometry: the first, in the admin's order
// (`public.assets.open_order`), that has any loadable geometry in THIS collection; a provider with
// none there is passed over for the next. Providers the order leaves out come after the listed
// ones, by display name; with no order stored, every provider is in display-name order.
//
// WHICH NODES. The provider's TOPMOST rows with geometry in the collection: the roll-up's `top`
// (`ada.assets.rollup`), the placed subjects whose geometry no row above them covers. Loaded
// together they draw the provider's whole placed geometry once -- a covering node and the rows it
// covers are never both loaded. It is what the Sources tab's "Load all" picks from the part of the
// tree it has opened, answered here for the whole collection without opening it: a row that carries
// no claim itself (a project root over its sites) is passed through to the highest rows that do.
//
// WHICH PROVIDERS. Those with geometry in the collection's roll-up. A collection read from the
// provider store is the store's whole collection, every provider in it; only the providers granted
// to the scope there may be loaded (`grantedHere`, applied by the caller).
//
// ALREADY LOADED. A node whose model is in the scene (any revision: the source name minus its
// `@revision`) is not loaded again, and counts as done. A provider whose nodes are all loaded is
// still the one chosen -- loading the next provider's copy beside it would draw the project twice.
//
// Pure, React-free and network-free: the command (`utils/scene/openProject`) fetches the inputs
// and runs the plan through the Sources tab's bulk load; this is unit-tested under `node --test`.

import type { ProviderGrant } from "./providerGrants";
import type { WireGeometryRollup } from "./types";
import { compareProjects } from "@/utils/sortProjects";

/** The public setting holding the provider order: a JSON array of provider ids. */
export const OPEN_ORDER_KEY = "public.assets.open_order";

/** The stored provider order: distinct, trimmed ids in their order. Missing or malformed is
 *  empty (unset), never an error: an unreadable order falls back to display-name order. */
export function parseOpenOrder(raw: unknown): string[] {
  let parsed: unknown = raw;
  if (typeof raw === "string") {
    if (!raw.trim()) return [];
    try {
      parsed = JSON.parse(raw);
    } catch {
      return [];
    }
  }
  if (!Array.isArray(parsed)) return [];
  const out: string[] = [];
  for (const item of parsed) {
    if (typeof item !== "string") continue;
    const id = item.trim();
    if (id && !out.includes(id)) out.push(id);
  }
  return out;
}

/** The stored form (JSON text; an empty order is stored as empty text, i.e. unset). */
export function serialiseOpenOrder(order: readonly string[]): string {
  const clean = parseOpenOrder([...order]);
  return clean.length ? JSON.stringify(clean) : "";
}

/** One provider of the collection: its display name, and its topmost subjects with geometry in
 *  the collection (empty: it has none there). */
export interface CollectionProvider {
  readonly id: string;
  readonly name: string;
  readonly top: readonly string[];
}

/** One grant of the scope, as `GET /scopes/{s}/provider-grants` lists it. */
export type OpenProjectGrant = Pick<ProviderGrant, "provider" | "collection" | "geometry">;

/** One node to load: the subject that owns its manifest, loaded whole. */
export interface OpenProjectNode {
  readonly provider: string;
  readonly collection: string;
  readonly subject: string;
}

export type OpenProjectPlan =
  | {
      readonly provider: string;
      /** The nodes still to load. Empty when every one is loaded. */
      readonly nodes: readonly OpenProjectNode[];
      /** The provider's nodes already in the scene. */
      readonly alreadyLoaded: number;
      /** Providers tried before it, in order, that had no geometry in the collection. */
      readonly passedOver: readonly string[];
    }
  | { readonly reason: string };

/** The source-name form of a node (`assets:<provider>/<collection>/<subject>`), without its
 *  revision: what "already loaded" compares. A node loaded as part of another (`#node`) is not it. */
function loadedNodeKeys(loaded: Iterable<string>): Set<string> {
  const out = new Set<string>();
  for (const name of loaded) {
    const m = /^assets:([^/]+)\/([^/]+)\/([^@#/]+)@[^#]*$/.exec(name);
    if (m) out.add(`${m[1]}/${m[2]}/${m[3]}`);
  }
  return out;
}

/** Whether `provider`'s geometry in `collection` may be loaded in the scope. A collection with a
 *  geometry grant is read from the provider store, and only its granted providers are the scope's;
 *  one with none is the scope's own, and all of it is. */
export function grantedHere(grants: readonly OpenProjectGrant[], provider: string, collection: string): boolean {
  const c = collection.toLowerCase();
  const covering = grants.filter((g) => g.geometry && (g.collection === null || g.collection.toLowerCase() === c));
  return !covering.length || covering.some((g) => g.provider === provider);
}

/** The providers in the order they are tried: the stored order first (ids not among `providers`
 *  dropped), then the rest by display name, then id. */
export function providerOrder(providers: readonly Pick<CollectionProvider, "id" | "name">[], order: readonly string[]): string[] {
  const names = new Map(providers.map((p) => [p.id, p.name]));
  const listed = parseOpenOrder([...order]).filter((id) => names.has(id));
  const rest = [...names.keys()]
    .filter((id) => !listed.includes(id))
    .sort((a, b) => compareProjects(names.get(a) || a, names.get(b) || b) || compareProjects(a, b));
  return [...listed, ...rest];
}

/** The refusal when no project is chosen. */
export const NO_PROJECT_CHOSEN = "No project is chosen. Choose one in the Sources tab's project list, then try again.";

/** Why a collection with a tree but no geometry cannot be loaded, short: the disabled command's reason. */
export function noGeometryShort(collection: string): string {
  return `${collection.toUpperCase()} has no published geometry to load`;
}

/** The same as the refusal's sentence: only the geometry is missing, the tree is there. */
export function noGeometryYet(collection: string): string {
  return `${noGeometryShort(collection)}. Its tree can still be browsed in the Sources tab.`;
}

/** The providers of the roll-up's collection the scope may load from, with their topmost subjects. */
export function collectionProviders(
  rollup: Pick<WireGeometryRollup, "collection" | "providers">,
  grants: readonly OpenProjectGrant[],
  nameOf: (id: string) => string = (id) => id,
): CollectionProvider[] {
  return Object.entries(rollup.providers ?? {})
    .filter(([id]) => grantedHere(grants, id, rollup.collection))
    .map(([id, section]) => ({ id, name: nameOf(id), top: section.top ?? [] }));
}

/** Whether any of `providers` has something to load: what the plan refuses on, and the command is disabled on. */
export function anyGeometry(providers: readonly Pick<CollectionProvider, "top">[]): boolean {
  return providers.some((p) => p.top.length > 0);
}

/** Whether `collection` is KNOWN to have nothing to load. False while its roll-up is not held (not
 *  read, failed, or another collection's). Grants not read are taken as none, which filters
 *  nothing out: then only a roll-up empty for every provider counts. */
export function knownWithoutGeometry(
  collection: string,
  rollup: Pick<WireGeometryRollup, "collection" | "providers"> | null,
  grants: readonly OpenProjectGrant[] | undefined,
): boolean {
  return rollup?.collection === collection && !anyGeometry(collectionProviders(rollup, grants ?? []));
}

/** Which models opening project `collection` loads, and from which provider; or why nothing can be. */
export function openProjectPlan(
  collection: string | null,
  providers: readonly CollectionProvider[],
  order: readonly string[],
  loaded: Iterable<string> = [],
): OpenProjectPlan {
  if (!collection) return { reason: NO_PROJECT_CHOSEN };
  if (!anyGeometry(providers)) return { reason: noGeometryYet(collection) };
  const inScene = loadedNodeKeys(loaded);
  const byId = new Map(providers.map((p) => [p.id, p]));
  const passedOver: string[] = [];
  for (const id of providerOrder(providers, order)) {
    const subjects = [...new Set(byId.get(id)?.top ?? [])];
    if (!subjects.length) {
      passedOver.push(id);
      continue;
    }
    const all = subjects.map((subject) => ({ provider: id, collection, subject }));
    const nodes = all.filter((n) => !inScene.has(`${n.provider}/${n.collection}/${n.subject}`));
    return { provider: id, nodes, alreadyLoaded: all.length - nodes.length, passedOver };
  }
  return { reason: noGeometryYet(collection) };
}

// --- editing the order (Admin > Providers) ------------------------------------------------------

/** `order` with `id` moved `delta` places (clamped to the ends); unchanged when `id` is not in it. */
export function moveInOrder(order: readonly string[], id: string, delta: number): string[] {
  const out = [...order];
  const at = out.indexOf(id);
  if (at < 0) return out;
  const to = Math.min(out.length - 1, Math.max(0, at + delta));
  out.splice(at, 1);
  out.splice(to, 0, id);
  return out;
}

/** `order` with `id` added last (once). */
export function addToOrder(order: readonly string[], id: string): string[] {
  return order.includes(id) ? [...order] : [...order, id];
}

/** `order` without `id`. */
export function removeFromOrder(order: readonly string[], id: string): string[] {
  return order.filter((x) => x !== id);
}

// --- failures in plain words ----------------------------------------------------------------------
//
// What the command shows a user says what could not be done and what to try. The client's message
// (`getAssetIndex(user:me, alpha) failed: 404 Not Found — ...`) is kept as `detail`, for the
// console, never as the text itself.

/** What was being done when it failed: reading the scope's projects, reading the project, reading
 *  which of its nodes carry geometry, loading one node, or anything else on the way. */
export type FailureStep = "projects" | "project" | "geometry" | "node" | "open";

export interface PlainFailure {
  /** The sentence to show. */
  readonly text: string;
  /** The technical message, for the console or a tooltip. */
  readonly detail: string;
}

/** The HTTP status of a failed request: an error's own `status` (the API client's `ApiError`), or
 *  the status its message names (`... failed: 404 ...`, as a stored error string keeps it). Null
 *  when there is none -- the server was not reached, or it was not a request that failed. */
export function failureStatus(error: unknown): number | null {
  const own = (error as { status?: unknown } | null)?.status;
  if (typeof own === "number" && own >= 100 && own < 600) return own;
  const m = /\bfailed: (\d{3})\b/.exec(failureDetail(error));
  return m ? Number(m[1]) : null;
}

function failureDetail(error: unknown): string {
  if (error instanceof Error) return error.message;
  return typeof error === "string" ? error : String(error);
}

/** The browser could not reach the server at all (`fetch` rejected). */
function unreachable(error: unknown): boolean {
  return /failed to fetch|networkerror|network request failed|load failed/i.test(failureDetail(error));
}

/** What to try, by what the server answered. */
function advice(status: number | null, offline: boolean, fallback: string): string {
  if (offline) return "Check your connection, then try again.";
  if (status === 401) return "Your sign-in may have expired: sign in again, then try again.";
  if (status === 403) return "You may not have access to it in this scope: ask an administrator for access.";
  if (status === 404) return "It may have been removed or renamed: refresh the Sources tab, then try again.";
  if (status !== null && status >= 500) return "The server had a problem: try again in a moment.";
  return fallback;
}

/** `error` from `step` on `what` (a project's name, a node's label), in plain words. */
export function plainFailure(step: FailureStep, what: string, error: unknown): PlainFailure {
  const status = failureStatus(error);
  const offline = status === null && unreachable(error);
  const answered = status !== null ? ` (it answered ${status})` : offline ? " (the server could not be reached)" : "";
  const detail = failureDetail(error);
  switch (step) {
    case "projects":
      return { text: `Could not read the projects of this scope from the server${answered}. ${advice(status, offline, "Try again, or open the Sources tab.")}`, detail };
    case "project":
      return { text: `Could not read project ${what} from the server${answered}. ${advice(status, offline, "Try again, or open it from the Sources tab.")}`, detail };
    case "geometry":
      return {
        text: `Could not find out which parts of ${what} have geometry${answered}. ${advice(status, offline, "Try again, or load them from the Sources tab.")}`,
        detail,
      };
    case "node":
      return {
        text: `Could not load ${what}${answered}. ${advice(status, offline, "Try loading it again from the Sources tab.")}`,
        detail,
      };
    case "open":
      return { text: `Could not open ${what}${answered}. ${advice(status, offline, "Try again, or open it from the Sources tab.")}`, detail };
  }
}
