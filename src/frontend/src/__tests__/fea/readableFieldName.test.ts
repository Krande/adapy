import {test} from "node:test";
import assert from "node:assert/strict";

import {fieldLabels, readableFieldName} from "@/utils/scene/fea/readableFieldName";

test("readable field names: Code_Aster's padded concept and field", () => {
    assert.equal(readableFieldName("modes___DEPL"), "Mode shapes - Displacement");
    assert.equal(readableFieldName("result2_DEPL"), "Result2 - Displacement");
    assert.equal(readableFieldName("stat____SIEF_ELGA"), "Static - Stress (integration points)");
    assert.equal(readableFieldName("stat____REAC_NODA"), "Static - Reaction forces");
    assert.equal(readableFieldName("modes___XXXX_YYYY"), "Mode shapes - Xxxx yyyy");
});

test("readable field names: a bare field key, and other solvers' keys fall back to words", () => {
    assert.equal(readableFieldName("DEPL"), "Displacement");
    assert.equal(readableFieldName("U"), "U");
    assert.equal(readableFieldName("DISPL_X"), "Displ X");
    assert.equal(readableFieldName("von_mises"), "Von mises");
    assert.equal(readableFieldName("case_1___stress"), "Case 1 - Stress");
    assert.equal(readableFieldName(""), "");
});

test("fields listed together: two that read the same are told apart by their raw names", () => {
    const labels = fieldLabels(["von_mises", "von__mises_", "U", "stat____DEPL"]);
    assert.equal(labels.get("U"), "U");
    assert.equal(labels.get("stat____DEPL"), "Static - Displacement");
    const same = fieldLabels(["von_mises", "Von_mises"]);
    assert.equal(same.get("von_mises"), "Von mises (von_mises)");
    assert.equal(same.get("Von_mises"), "Von mises (Von_mises)");
});
