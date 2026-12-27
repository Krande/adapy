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

test("a URL that ends in a slash names no file", () => {
  assert.equal(fileNameFromUrl("http://host/models/"), "");
});
