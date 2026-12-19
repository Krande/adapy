// Shared loader for the OCC-free adacpp emscripten ES6 modules served from /wasm (adacpp_step_glb,
// adacpp_glb_diff, …). Each module is MODULARIZE+EXPORT_ES6, so its default export is the factory.
// Use from inside a Web Worker (the modules expect a worker for OPFS / off-main-thread compute).
//
// Adding a new wasm-backed task: build the embind module into public/wasm/, then call
// loadEmscriptenModule<MyApi>("/wasm/<name>.js") from a small worker (see diffConverter.worker.ts).

/**
 * `url` made absolute against the page's origin when it is root-relative.
 *
 * A worker bundled inline (`?worker&inline`) runs from a `blob:` URL, and a
 * root-relative specifier cannot be resolved against one: `import("/wasm/x.js")`
 * there fails with "Failed to resolve module specifier" before anything is
 * fetched. The beam-solid expander is such a worker, so every compact-baked beam
 * fell back to a line. A blob URL's origin is the page's, so prefixing it
 * reaches the same file a page-level import would.
 */
export function resolveModuleUrl(url: string, origin: string | null | undefined): string {
  if (!url.startsWith("/") || url.startsWith("//")) return url;
  if (!origin || origin === "null") return url;
  return `${origin}${url}`;
}

export async function loadEmscriptenModule<T>(url: string): Promise<T> {
  const origin = (globalThis as {location?: {origin?: string}}).location?.origin;
  const mod = await import(/* @vite-ignore */ resolveModuleUrl(url, origin));
  const create = (mod.default ?? mod) as () => Promise<T>;
  return await create();
}

const moduleCache = new Map<string, Promise<unknown>>();

/**
 * The module at `url`, loaded once per worker: every caller shares the one instance.
 *
 * A load that fails is forgotten, so the next call tries again. Keeping the rejected promise
 * would make one failed fetch (a dropped connection, a deploy swapping the file mid-request)
 * fail every later call until the page is reloaded. Callers that were already waiting on the
 * failed load still get its rejection.
 *
 * `load` is the loader to use; tests pass their own.
 */
export function cachedModule<T>(url: string, load: (url: string) => Promise<T> = loadEmscriptenModule): Promise<T> {
  const cached = moduleCache.get(url) as Promise<T> | undefined;
  if (cached) return cached;
  // `load` may throw synchronously; that is a failed load like any other.
  const loading = (async () => load(url))();
  moduleCache.set(url, loading);
  loading.catch(() => {
    // Only if it is still the cached one: a retry may already have replaced it.
    if (moduleCache.get(url) === loading) moduleCache.delete(url);
  });
  return loading;
}
