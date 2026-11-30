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
    opts?: { chunk?: number; parallel?: number },
  ): Promise<void>;
  stats: { networkBytes: number; cacheBytes: number; filledBytes: number; writable: boolean };
  close(): Promise<void>;
} | null;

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
].map((h) => declaration(src, h));
const openSourceCache = new Function(`${code.join("\n")}\nreturn openSourceCache;`)() as (
  storage: unknown,
  key: string,
  size: number,
  fetchRange: (o: number, n: number) => Uint8Array,
) => Promise<Cache>;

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
    assert.match(src, /if \(cache && job\.format !== "fea_case"\) \{[\s\S]*?await cache\.fill\(asyncRangeFetch\(job\.url, job\.headers\)/);
  });

  it("the worker wires it in front of the range reader of a streamed FEA bake", () => {
    assert.match(src, /cache = job\.cacheKey \? await openSourceCache\(self\.navigator && self\.navigator\.storage, job\.cacheKey, total, net\) : null;/);
    assert.match(src, /pyodide\.globals\.set\("_wcs_fetch", viaMemfs\(cache \? cache\.read : net\)\);/);
    assert.match(src, /type: "fea-source-cache", reqId/);
  });
});
