import {test} from "node:test";
import assert from "node:assert/strict";

import {fileNameFromUrl} from "@/utils/fileNameFromUrl";

const BLOBS = "http://host/api/scopes/s/blobs/";

test("a key in a folder gives the file's own name", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}${encodeURIComponent("models/sub/a.glb")}`), "a.glb");
});

test("a plain name is kept", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}a.glb`), "a.glb");
});

test("the query string and fragment are dropped, slashes in them included", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}models%2Fa.glb?sig=x/y%2Fz#frag/q`), "a.glb");
});

test("a space is decoded", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}${encodeURIComponent("my models/part a.glb")}`), "part a.glb");
});

test("a lone % is shown as it is", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}50%.glb`), "50%.glb");
});

test("a % that starts no escape stays, and what is around it is still decoded", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}models%2F50%.glb`), "50%.glb");
  assert.equal(fileNameFromUrl(`${BLOBS}models%2F50% of%20it%zz.glb`), "50% of it%zz.glb");
  assert.equal(fileNameFromUrl(`${BLOBS}${encodeURIComponent("models/50%.glb")}`), "50%.glb");
});

test("an escape that is not UTF-8 does not throw, and the folder is still left out", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}models%2F%E6.glb`), "%E6.glb");
});

test("a name is decoded once", () => {
  assert.equal(fileNameFromUrl(`${BLOBS}${encodeURIComponent("models/a%2Fb.glb")}`), "a%2Fb.glb");
  assert.equal(fileNameFromUrl(`${BLOBS}${encodeURIComponent("models/blåbær.glb")}`), "blåbær.glb");
});

test("a URL that ends in a slash names no file", () => {
  assert.equal(fileNameFromUrl("http://host/models/"), "");
});
