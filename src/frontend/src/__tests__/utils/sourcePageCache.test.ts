// The OPFS copy of a streamed source (pyodide_worker.js openSourceCache), run from the
// worker's own source over an in-memory OPFS: what it serves, what it fetches, when it
// starts over, how it makes room, and that without OPFS a read is a plain network read.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

const WORKER = path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js");

function declaration(src: string, head: string): string {
  const start = src.indexOf(head);
  assert.ok(start >= 0, head);
  const end = head.startsWith("const ") ? src.indexOf(";\n", start) + 2 : src.indexOf("\n}\n", start) + 3;
  return src.slice(start, end);
}

type Cache = {
  read(offset: number, length: number): Uint8Array;
  fill(
    fetchAsync: (o: number, n: number) => Promise<Uint8Array>,
    onProgress?: (done: number, total: number) => void,
    opts?: { chunk?: number; parallel?: number; ranges?: Array<[number, number]> },
  ): Promise<{ ok: boolean; error?: string }>;
  stats: { networkBytes: number; cacheBytes: number; filledBytes: number; writable: boolean; plannedBytes?: number };
  close(): Promise<void>;
} | null;

type RenewableUrl = {
  url: string;
  renewals: number;
  due(): boolean;
  getSync(): string;
  get(): Promise<string>;
};

const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");
const code = [
  "const SOURCE_CACHE_DIR",
  "const SOURCE_CACHE_PAGE",
  "const SOURCE_FILL_CHUNK",
  "const SOURCE_FILL_PARALLEL",
  "function sourceCacheName(",
  "async function readCacheMeta(",
  "async function writeCacheMeta(",
  "async function makeCacheRoom(",
  "async function openSourceCache(",
  "function urlForLog(",
  "const SOURCE_URL_RENEW_MARGIN_MS",
  "const SOURCE_URL_MAX_RENEWALS",
  "const SOURCE_URL_REFUSED",
  "function renewableSourceUrl(",
  "const REFUSED_WHY",
  "function syncRangeFetch(",
  "function asyncRangeFetch(",
].map((h) => declaration(src, h));
// The worker's log, collected; `fetch` and `XMLHttpRequest` are the test's (see the fake store below).
const logs: string[] = [];
const worker = new Function(
  "logs",
  "fetchImpl",
  "xhrClass",
  "const log = (m) => logs.push(m);\nconst fetch = (...a) => fetchImpl(...a);\n" +
    "function XMLHttpRequest() { return new (xhrClass())(); }\n" +
    `${code.join("\n")}\nreturn {openSourceCache, renewableSourceUrl, syncRangeFetch, asyncRangeFetch};`,
)(
  logs,
  (...a: unknown[]) => fakeFetch(...(a as [string, { headers: Record<string, string> }])),
  () => FakeXhrProxy,
) as {
  openSourceCache: (
    storage: unknown,
    key: string,
    size: number,
    fetchRange: (o: number, n: number) => Uint8Array,
    opts?: { etag?: string | null },
  ) => Promise<Cache>;
  renewableSourceUrl: (
    url: string,
    opts: {
      expiresInSeconds?: number;
      renewAsync?: (() => Promise<{ url: string; expiresInSeconds?: number }>) | null;
      renewSync?: (() => { url: string; expiresInSeconds?: number }) | null;
      now?: () => number;
    },
  ) => RenewableUrl;
  syncRangeFetch: (src: string | RenewableUrl, headers?: Record<string, string>) => (o: number, n: number) => Uint8Array;
  asyncRangeFetch: (src: string | RenewableUrl, headers?: Record<string, string>) => (o: number, n: number) => Promise<Uint8Array>;
};
// The store names the source's version, as a presigned URL's answer does; a test of another one says so.
const openSourceCache: typeof worker.openSourceCache = (storage, key, size, fetchRange, opts = { etag: '"v1"' }) =>
  worker.openSourceCache(storage, key, size, fetchRange, opts);

// ── a presigned-URL store: URLs expire, and an expired one fails like a CORS error ──
// `?v=<n>` names a URL's generation; generations below `store.minValid` have expired.
const store = { bytes: new Uint8Array(0), minValid: 0, requests: 0 };

function served(url: string, range: string): { status: number; body?: Uint8Array } {
  store.requests++;
  const v = Number(new URL(url).searchParams.get("v") ?? "0");
  if (v < store.minValid) return { status: 0 }; // what the browser makes of a 403 without CORS headers
  const m = /bytes=(\d+)-(\d+)/.exec(range)!;
  return { status: 206, body: store.bytes.slice(Number(m[1]), Number(m[2]) + 1) };
}

async function fakeFetch(url: string, init: { headers: Record<string, string> }) {
  const r = served(url, init.headers.Range);
  if (r.status === 0) throw new TypeError("Failed to fetch");
  return { status: r.status, statusText: "", arrayBuffer: async () => r.body!.buffer };
}

class FakeXhrProxy {
  status = 0;
  statusText = "";
  responseType = "";
  response: ArrayBuffer | null = null;
  private url = "";
  private headers: Record<string, string> = {};
  open(_m: string, url: string) {
    this.url = url;
  }
  setRequestHeader(k: string, v: string) {
    this.headers[k] = v;
  }
  send() {
    const r = served(this.url, this.headers.Range);
    if (r.status === 0) throw new Error("NetworkError: Failed to execute 'send' on 'XMLHttpRequest'");
    this.status = r.status;
    this.response = r.body!.slice().buffer;
  }
}

const PAGE = 1 << 20;

// ── an in-memory OPFS ─────────────────────────────────────────────────────────
class MemFile {
  kind = "file" as const;
  data = new Uint8Array(0);
  locked = false;
  async getFile() {
    const d = this.data;
    return { text: async () => new TextDecoder().decode(d) };
  }
  async createWritable() {
    const chunks: Uint8Array[] = [];
    return {
      write: async (v: string | Uint8Array) => void chunks.push(typeof v === "string" ? new TextEncoder().encode(v) : v),
      close: async () => {
        const n = chunks.reduce((a, c) => a + c.length, 0);
        this.data = new Uint8Array(n);
        let o = 0;
        for (const c of chunks) {
          this.data.set(c, o);
          o += c.length;
        }
      },
    };
  }
  async createSyncAccessHandle() {
    if (this.locked) throw new Error("NoModificationAllowedError: locked");
    this.locked = true;
    const f = this;
    return {
      read(buf: Uint8Array, { at }: { at: number }) {
        const n = Math.max(0, Math.min(buf.length, f.data.length - at));
        buf.set(f.data.subarray(at, at + n));
        return n;
      },
      write(buf: Uint8Array, { at }: { at: number }) {
        if (storage.full) throw new Error("QuotaExceededError");
        if (at + buf.length > f.data.length) {
          const grown = new Uint8Array(at + buf.length);
          grown.set(f.data);
          f.data = grown;
        }
        f.data.set(buf, at);
        return buf.length;
      },
      truncate(n: number) {
        const t = new Uint8Array(n);
        t.set(f.data.subarray(0, n));
        f.data = t;
      },
      getSize: () => f.data.length,
      flush() {},
      close() {
        f.locked = false;
      },
    };
  }
}

class MemDir {
  kind = "directory" as const;
  children = new Map<string, MemDir | MemFile>();
  async getDirectoryHandle(name: string, opts: { create?: boolean } = {}) {
    let c = this.children.get(name);
    if (!c) {
      if (!opts.create) throw new Error("NotFoundError");
      c = new MemDir();
      this.children.set(name, c);
    }
    return c as MemDir;
  }
  async getFileHandle(name: string, opts: { create?: boolean } = {}) {
    let c = this.children.get(name);
    if (!c) {
      if (!opts.create) throw new Error("NotFoundError");
      c = new MemFile();
      this.children.set(name, c);
    }
    return c as MemFile;
  }
  async removeEntry(name: string) {
    this.children.delete(name);
  }
  async *entries() {
    for (const e of this.children) yield e;
  }
  bytes(): number {
    let n = 0;
    for (const c of this.children.values()) n += c instanceof MemDir ? c.bytes() : c.data.length;
    return n;
  }
}

let root = new MemDir();
const storage = {
  quota: 64 * PAGE,
  full: false,
  getDirectory: async () => root,
  estimate: async () => ({ quota: storage.quota, usage: root.bytes() }),
};

function source(size: number, seed = 1) {
  const bytes = new Uint8Array(size);
  for (let i = 0; i < size; i++) bytes[i] = (i * 31 + seed) & 0xff;
  let network = 0;
  return {
    bytes,
    get network() {
      return network;
    },
    fetch: (o: number, n: number) => {
      network += n;
      return bytes.slice(o, o + n);
    },
  };
}

async function readAll(cache: NonNullable<Cache>, size: number) {
  const out = new Uint8Array(size);
  for (let o = 0; o < size; o += PAGE) out.set(cache.read(o, Math.min(PAGE, size - o)), o);
  return out;
}

describe("the OPFS copy of a streamed source", () => {
  it("a first pass fetches every page; the next is served from the copy", async () => {
    root = new MemDir();
    const size = 5 * PAGE + 1234;
    const s = source(size);
    const first = (await openSourceCache(storage, "results/a.sin", size, s.fetch))!;
    assert.deepEqual(await readAll(first, size), s.bytes);
    await first.close();
    const net1 = s.network;
    assert.ok(net1 >= size, "every page fetched once");
    const second = (await openSourceCache(storage, "results/a.sin", size, s.fetch))!;
    assert.deepEqual(await readAll(second, size), s.bytes);
    // Only the head and tail pages that check the identity: everything else is local.
    assert.equal(s.network - net1, PAGE + 1234);
    assert.equal(second.stats.cacheBytes, size);
    await second.close();
  });

  it("another version of the source under the same key is not served: the copy starts over", async () => {
    root = new MemDir();
    const size = 3 * PAGE;
    const a = source(size, 1);
    const c1 = (await openSourceCache(storage, "results/b.sin", size, a.fetch))!;
    await readAll(c1, size);
    await c1.close();
    const b = source(size, 7); // re-solved: other bytes, same size
    const c2 = (await openSourceCache(storage, "results/b.sin", size, b.fetch))!;
    assert.deepEqual(await readAll(c2, size), b.bytes);
    // Only the head and tail it fetched afresh to check the identity are local now.
    assert.ok(c2.stats.cacheBytes <= 2 * PAGE);
    await c2.close();
    // And a size change is another version too.
    const c3 = (await openSourceCache(storage, "results/b.sin", size + PAGE, source(size + PAGE, 7).fetch))!;
    c3.read(PAGE, PAGE);
    assert.equal(c3.stats.cacheBytes, 0);
    await c3.close();
  });

  it("makes room by evicting the least recently used copies, and reads plainly when none is enough", async () => {
    root = new MemDir();
    storage.quota = 10 * PAGE;
    const size = 4 * PAGE;
    for (const [key, seed] of [["old.sin", 1], ["newer.sin", 2]] as const) {
      const c = (await openSourceCache(storage, key, size, source(size, seed).fetch))!;
      await readAll(c, size);
      await c.close();
      await new Promise((r) => setTimeout(r, 2));
    }
    // A third copy does not fit beside both: the least recently used one goes.
    const third = (await openSourceCache(storage, "third.sin", size, source(size, 3).fetch))!;
    assert.ok(third);
    const names = [...(await root.getDirectoryHandle("adapy-source-cache-v1")).children.keys()];
    assert.ok(!names.includes("old.sin") && names.includes("newer.sin"), names.join(","));
    await third.close();
    // A source larger than the whole quota: no copy at all, the reads go to the network.
    assert.equal(await openSourceCache(storage, "huge.sin", 20 * PAGE, source(20 * PAGE).fetch), null);
    storage.quota = 64 * PAGE;
  });

  it("a write the quota refuses leaves the reads on the network", async () => {
    root = new MemDir();
    const size = 3 * PAGE;
    const s = source(size);
    const c = (await openSourceCache(storage, "q.sin", size, s.fetch))!;
    storage.full = true;
    assert.deepEqual(await readAll(c, size), s.bytes);
    assert.equal(c.stats.writable, false);
    storage.full = false;
    await c.close();
  });

  it("without OPFS there is no copy (a plain network read)", async () => {
    assert.equal(await openSourceCache(undefined, "x.sin", PAGE, source(PAGE).fetch), null);
    assert.equal(await openSourceCache({}, "x.sin", PAGE, source(PAGE).fetch), null);
    const broken = { getDirectory: async () => { throw new Error("SecurityError"); }, estimate: storage.estimate };
    assert.equal(await openSourceCache(broken, "x.sin", PAGE, source(PAGE).fetch), null);
  });

  it("a fill downloads every page it does not hold, a few large ranges at a time; the reads are then local", async () => {
    root = new MemDir();
    const size = 9 * PAGE + 77;
    const s = source(size);
    const c = (await openSourceCache(storage, "fill.sin", size, s.fetch))!;
    const asked: Array<[number, number]> = [];
    let inFlight = 0;
    let most = 0;
    const fetchAsync = async (o: number, n: number) => {
      asked.push([o, n]);
      inFlight++;
      most = Math.max(most, inFlight);
      await new Promise((r) => setTimeout(r, 1));
      inFlight--;
      return s.bytes.slice(o, o + n);
    };
    const progress: number[] = [];
    await c.fill(fetchAsync, (done) => progress.push(done), { chunk: 3 * PAGE, parallel: 2 });
    // Head and tail were fetched to check the copy: the ranges holding only those are skipped.
    assert.deepEqual(asked.map(([o]) => o).sort((a, b) => a - b), [0, 3 * PAGE, 6 * PAGE]);
    assert.equal(most, 2, "two at a time");
    assert.equal(progress.at(-1), c.stats.filledBytes);
    const before = s.network;
    assert.deepEqual(await readAll(c, size), s.bytes);
    assert.equal(s.network, before, "nothing read synchronously after the fill");
    assert.equal(c.stats.cacheBytes, size);
    await c.close();

    // The next open holds every page: nothing to fill.
    const again = (await openSourceCache(storage, "fill.sin", size, s.fetch))!;
    asked.length = 0;
    await again.fill(fetchAsync);
    assert.equal(asked.length, 0);
    await again.close();
  });

  it("a fill that fails part way is not a failed read: what it did not fetch is fetched as before", async () => {
    root = new MemDir();
    const size = 6 * PAGE;
    const s = source(size);
    const c = (await openSourceCache(storage, "broken-fill.sin", size, s.fetch))!;
    let n = 0;
    await c.fill(async (o, len) => {
      if (n++ === 1) throw new Error("network gone");
      return s.bytes.slice(o, o + len);
    }, undefined, { chunk: 2 * PAGE, parallel: 1 });
    assert.deepEqual(await readAll(c, size), s.bytes);
    await c.close();
  });

  it("the worker fills the copy before a base bake reads it, not before a case bake", () => {
    assert.match(src, /if \(cache && job\.format !== "fea_case"\) \{[\s\S]*?const fetchAsync = asyncRangeFetch\(src, job\.headers\);/);
    // From the server's record index: only the planned ranges. Without one: the whole file.
    assert.match(src, /await cache\.fill\(\s*fetchAsync,[\s\S]*?\{ranges: planned\.ranges\},/);
    assert.match(src, /await cache\.fill\(fetchAsync, progress\(/);
  });

  it("the worker wires it in front of the range reader of a streamed FEA bake", () => {
    assert.match(src, /cache = job\.cacheKey\s*\? await openSourceCache\(self\.navigator && self\.navigator\.storage, job\.cacheKey, total, net, \{etag: job\.etag \|\| null\}\)/);
    assert.match(src, /pyodide\.globals\.set\("_wcs_fetch", viaMemfs\(cache \? cache\.read : net\)\);/);
    assert.match(src, /type: "fea-source-cache", reqId/);
  });

  it("the FEA stack installs while the source downloads, not before", () => {
    const body = declaration(src, "async function runFeaBakeStream(");
    const start = body.indexOf('const stacks = ensureStacks("fea", "glb");');
    assert.ok(start >= 0, "the install starts first, unawaited");
    assert.ok(body.indexOf("await stacks;") > body.indexOf("await cache.fill("), "and is awaited after the download");
    assert.doesNotMatch(body, /await ensureStacks\(/);
  });
});

describe("a download cut short resumes", () => {
  it("a first fill that never closed (a reload, a killed worker) is resumed, not started over", async () => {
    root = new MemDir();
    const size = 8 * PAGE;
    const s = source(size);
    const c = (await openSourceCache(storage, "cut.sin", size, s.fetch))!;
    let n = 0;
    await c.fill(async (o, len) => {
      if (n++ === 2) throw new Error("tab closed");
      return s.bytes.slice(o, o + len);
    }, undefined, { chunk: 2 * PAGE, parallel: 1 });
    // No close: the worker is gone, and with it its handles' locks.
    const unlock = (d: MemDir) => {
      for (const ch of d.children.values()) ch instanceof MemDir ? unlock(ch) : (ch.locked = false);
    };
    unlock(root);
    const again = (await openSourceCache(storage, "cut.sin", size, s.fetch))!;
    const asked: number[] = [];
    await again.fill(async (o, len) => {
      asked.push(o);
      return s.bytes.slice(o, o + len);
    }, undefined, { chunk: 2 * PAGE, parallel: 1 });
    // The first two chunks (head and tail aside) were held: only the rest is fetched.
    assert.deepEqual(asked, [4 * PAGE, 6 * PAGE]);
    assert.deepEqual(await readAll(again, size), s.bytes);
    await again.close();
  });

  it("a copy of another version of the object (its ETag) starts over; of the same one, it is kept", async () => {
    root = new MemDir();
    const size = 4 * PAGE;
    const s = source(size);
    const c = (await openSourceCache(storage, "tagged.sin", size, s.fetch, { etag: '"v1"' }))!;
    await readAll(c, size);
    await c.close();
    const same = (await openSourceCache(storage, "tagged.sin", size, s.fetch, { etag: '"v1"' }))!;
    await readAll(same, size);
    assert.equal(same.stats.cacheBytes, size);
    await same.close();
    // Re-uploaded: same bytes at head and tail, same size, another ETag.
    const other = (await openSourceCache(storage, "tagged.sin", size, s.fetch, { etag: '"v2"' }))!;
    other.read(PAGE, PAGE);
    assert.equal(other.stats.cacheBytes, 0);
    await other.close();
  });

  it("a file changed only in its middle is read anew when its version is not known, then or now", async () => {
    for (const [then, now] of [[null, '"v2"'], ['"v1"', null], [null, null]]) {
      root = new MemDir();
      const size = 4 * PAGE;
      const s = source(size);
      const first = (await openSourceCache(storage, "middle.sin", size, s.fetch, { etag: then }))!;
      await readAll(first, size);
      await first.close();
      s.bytes[PAGE + 7] ^= 0xff; // the head and the tail are as they were
      const again = (await openSourceCache(storage, "middle.sin", size, s.fetch, { etag: now }))!;
      // Not deepEqual: the difference of two megabytes takes more memory than there is.
      assert.ok(Buffer.from(await readAll(again, size)).equals(Buffer.from(s.bytes)), `${then} -> ${now}`);
      await again.close();
    }
  });
});

describe("a fill of the ranges the bake reads", () => {
  it("downloads only the pages of the planned ranges, in page-aligned chunks", async () => {
    root = new MemDir();
    const size = 20 * PAGE;
    const s = source(size);
    const c = (await openSourceCache(storage, "planned.sin", size, s.fetch))!;
    const asked: Array<[number, number]> = [];
    const r = await c.fill(async (o, len) => {
      asked.push([o, len]);
      return s.bytes.slice(o, o + len);
    }, undefined, { chunk: 2 * PAGE, parallel: 3, ranges: [[3 * PAGE, 6 * PAGE], [10 * PAGE + 5, 11 * PAGE]] });
    assert.ok(r.ok);
    assert.deepEqual(asked.sort((a, b) => a[0] - b[0]), [[3 * PAGE, 2 * PAGE], [5 * PAGE, PAGE], [10 * PAGE, PAGE]]);
    assert.equal(c.stats.plannedBytes, 4 * PAGE);
    const before = s.network;
    c.read(3 * PAGE, 3 * PAGE);
    c.read(10 * PAGE, PAGE);
    assert.equal(s.network, before, "the planned pages are read locally");
    c.read(15 * PAGE, PAGE);
    assert.equal(s.network, before + PAGE, "and anything else as before");
    await c.close();
  });
});

describe("a presigned source URL that expires mid-download", () => {
  const SIZE = 12 * PAGE;
  const versioned = (v: number) => `https://store.invalid/results/big.sin?v=${v}&X-Amz-Signature=secret`;

  function renewable(clock: { t: number }, expiresInSeconds = 900) {
    let v = 1;
    const asked = { async: 0, sync: 0 };
    const url = worker.renewableSourceUrl(versioned(1), {
      expiresInSeconds,
      now: () => clock.t,
      renewAsync: async () => {
        asked.async++;
        return { url: versioned(++v), expiresInSeconds };
      },
      renewSync: () => {
        asked.sync++;
        return { url: versioned(++v), expiresInSeconds };
      },
    });
    return { url, asked };
  }

  it("a fill survives the URL expiring: the 'Failed to fetch' renews it and the range is read again", async () => {
    root = new MemDir();
    store.bytes = source(SIZE).bytes;
    store.minValid = 0;
    const clock = { t: 0 };
    const { url, asked } = renewable(clock, 0); // no stated expiry: only a failure renews it
    const c = (await openSourceCache(storage, "expiring.sin", SIZE, worker.syncRangeFetch(url)))!;
    let chunks = 0;
    const r = await c.fill(
      async (o, n) => {
        // Expires after the second chunk, as a 15-minute URL does part way through a slow download.
        if (++chunks === 3) store.minValid = 2;
        return worker.asyncRangeFetch(url)(o, n);
      },
      undefined,
      { chunk: 2 * PAGE, parallel: 1 },
    );
    assert.ok(r.ok, r.error);
    assert.equal(asked.async, 1);
    assert.equal(url.renewals, 1);
    assert.deepEqual(await readAll(c, SIZE), store.bytes);
    assert.ok(logs.some((m) => /download URL expired or was refused.*renewed it/.test(m)), logs.join("\n"));
    await c.close();
  });

  it("a synchronous read renews it too (a NetworkError, not a readable 403)", () => {
    store.bytes = source(SIZE).bytes;
    store.minValid = 0;
    const clock = { t: 0 };
    const { url, asked } = renewable(clock, 0);
    const read = worker.syncRangeFetch(url);
    assert.equal(read(0, 16).length, 16);
    store.minValid = 2;
    assert.deepEqual(read(PAGE, 16), store.bytes.slice(PAGE, PAGE + 16));
    assert.equal(asked.sync, 1);
  });

  it("is renewed before it expires, so no read fails at all", async () => {
    store.bytes = source(SIZE).bytes;
    store.minValid = 0;
    const clock = { t: 0 };
    const { url, asked } = renewable(clock, 900);
    const read = worker.asyncRangeFetch(url);
    await read(0, 16);
    clock.t = 800_000; // within two minutes of the 900 s expiry
    const requests = store.requests;
    await read(16, 16);
    assert.equal(asked.async, 1);
    assert.equal(store.requests, requests + 1, "renewed first, then one request");
    assert.ok(!url.due());
  });

  it("a URL that cannot be renewed fails the read, without its signature in the message", () => {
    store.bytes = source(SIZE).bytes;
    store.minValid = 5;
    const read = worker.syncRangeFetch(versioned(1));
    assert.throws(() => read(0, 16), (err: Error) => /range fetch failed/.test(err.message) && !/secret/.test(err.message));
  });
});
