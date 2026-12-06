// The form-input channel: the focused text field's text read as it is typed, put back into the same
// field (found by its label) when it plays, and the field's own value given back when the typing ends;
// a password field and a field with nothing to find it by are not recorded.
import assert from "node:assert/strict";
import {test} from "node:test";

import {fieldName, makeFormInputChannel, type FormInputDocument} from "@/state/animation/formInputChannel";

function field(attrs: Record<string, string>, value = "", tagName = "INPUT", type = "text") {
    return {tagName, type, value, defaultValue: value, getAttribute: (n: string) => attrs[n] ?? null};
}

function page(fields: ReturnType<typeof field>[]) {
    const listeners = new Map<string, Set<() => void>>();
    const doc: FormInputDocument & {fire(type: string): void} = {
        activeElement: null,
        querySelectorAll: () => fields,
        addEventListener: (type, l) => void (listeners.get(type) ?? listeners.set(type, new Set()).get(type)!).add(l),
        removeEventListener: (type, l) => void listeners.get(type)?.delete(l),
        fire: (type) => listeners.get(type)?.forEach((l) => l()),
    };
    return doc;
}

test("a field is named by its label; a password or a field with no label is not", () => {
    assert.equal(fieldName(field({"aria-label": "Rename Space_01"})), "input|Rename Space_01");
    assert.equal(fieldName(field({name: "notes"}, "", "TEXTAREA")), "textarea|notes");
    assert.equal(fieldName(field({"aria-label": "Password"}, "", "INPUT", "password")), null);
    assert.equal(fieldName(field({})), null);
    assert.equal(fieldName({tagName: "DIV", getAttribute: () => "x"}), null);
});

test("typing is read from the focused field, and a step is asked for on each keystroke", () => {
    const rename = field({"aria-label": "Rename Space_01"}, "Space_01");
    const doc = page([rename]);
    const channel = makeFormInputChannel(() => doc);
    let changes = 0;
    const off = channel.subscribe(() => changes++);
    assert.equal(channel.capture(), null, "nothing focused");
    doc.activeElement = rename;
    rename.value = "Works";
    doc.fire("input");
    assert.deepEqual(channel.capture(), {field: "input|Rename Space_01", text: "Works"});
    assert.equal(changes, 1);
    off();
    doc.fire("input");
    assert.equal(changes, 1, "unsubscribed");
});

test("played back: the text goes into the same field, and the field's own value comes back after", () => {
    const pos = field({"aria-label": "Position X"}, "0");
    const name = field({"aria-label": "Name of space Workshop"}, "Workshop");
    const doc = page([pos, name]);
    const channel = makeFormInputChannel(() => doc);
    channel.apply({field: "input|Position X", text: "6"});
    assert.equal(pos.value, "6");
    channel.apply({field: "input|Name of space Workshop", text: "Sto"});
    assert.equal(pos.value, "0", "the first field given back when another is typed into");
    assert.equal(name.value, "Sto");
    channel.apply(null);
    assert.equal(name.value, "Workshop", "typing ended: the field's own value");
    channel.apply({field: "input|Not on screen", text: "x"});
    assert.equal(name.value, "Workshop");
});
