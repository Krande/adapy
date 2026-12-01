// A wasm heap past 2 GiB hands back `_malloc` pointers at or above 2^31. Read as a signed int (a pointer
// a binding returns as one, or `p >> 2`), such a pointer is negative, and a typed-array write at it
// throws "offset is out of bounds". Every heap index the three.js-free viewport and the adacpp scene
// sync compute from a pointer is taken unsigned: `p >>> 0` for bytes, `p >>> 2` for 32-bit words.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {dirname, join} from "node:path";
import {test} from "node:test";
import {fileURLToPath} from "node:url";

const src = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const read = (rel: string) => readFileSync(join(src, rel), "utf8").replace(/\r\n/g, "\n");
const FILES = ["viewport/native/nativeScene.ts", "viewport/adacpp/sceneSync.ts", "viewport/native/nativeResultLayer.ts"];

test("a pointer past 2 GiB, read signed, is a negative index; unsigned it is the right one", () => {
    const signed = (2 ** 31 + 1024) | 0; // what a signed i32 makes of it
    assert.ok(signed < 0);
    assert.equal(signed >>> 0, 2 ** 31 + 1024);
    assert.equal(signed >>> 2, (2 ** 31 + 1024) / 4);
    assert.ok(signed >> 2 < 0, "the signed shift the code used to take");
    const heap = new Uint8Array(16);
    assert.throws(() => heap.set([1], signed), RangeError, "a negative offset is out of bounds");
});

test("the viewport's heap writes take their pointers unsigned", () => {
    for (const file of FILES) {
        const text = read(file);
        assert.doesNotMatch(text, /[^>]>> 2\b/, `${file}: a word index from a pointer is \`>>> 2\``);
        for (const m of text.matchAll(/HEAPU8\.set\(([^;]+)\);/g)) {
            assert.match(m[1], />>> 0/, `${file}: HEAPU8.set(${m[1]}) takes its pointer unsigned`);
        }
    }
});
