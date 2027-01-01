// The browser's half of the shared joint id vectors: tests/core/clash/test_joint_ids.py reads the
// same file, so a browser check and a worker's give one joint one id.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { jointIds, type JointToIdentify } from "@/services/clash/jointIds";

const here = dirname(fileURLToPath(import.meta.url));
const path = resolve(here, "../../../../../tests/core/clash/vectors/joint_id_vectors.json");
const vectors = JSON.parse(readFileSync(path, "utf-8")) as {
  results: { why: string; joints: (JointToIdentify & { id: string })[] }[];
};

for (const { why, joints } of vectors.results) {
  test(why, async () => {
    const ids = await jointIds(joints);
    assert.deepEqual(ids, joints.map((j) => j.id));
    assert.equal(new Set(ids).size, ids.length);
  });
}
