// The classic top bar's right-click menu: hide the button under the pointer, put back a hidden one.
import {test} from "node:test";
import assert from "node:assert/strict";

import {toolbarMenuItems} from "@/layout/presets/toolbarButtonMenu";
import {CORE_PANEL_IDS} from "@/layout/corePanelIds";

const choices = [
    {id: "a", label: "Alpha"},
    {id: "b", label: "Beta", hint: "The second"},
    {id: "c", label: "Gamma"},
];

function recorder() {
    const calls: string[] = [];
    return {calls, act: {setShown: (id: string, on: boolean) => calls.push(`${id}:${on}`), showAll: () => calls.push("all")}};
}

test("on a button: hide it, and add one of those hidden", () => {
    const {calls, act} = recorder();
    const items = toolbarMenuItems("a", choices, ["b"], act);
    assert.deepEqual(items.map((i) => i.key), ["hide", "add"]);
    assert.equal(items[0].label, 'Hide "Alpha"');
    items[0].onClick();
    const add = items[1];
    assert.equal(add.disabled, false);
    assert.deepEqual(add.items!.map((i) => i.label), ["Beta"]);
    assert.equal(add.items![0].title, "The second");
    add.items![0].onClick();
    assert.deepEqual(calls, ["a:false", "b:true"]);
});

test("between buttons: only add, and show all once more than one is hidden", () => {
    const {calls, act} = recorder();
    const items = toolbarMenuItems(null, choices, ["b", "c"], act);
    assert.deepEqual(items.map((i) => i.key), ["add", "all"]);
    items[1].onClick();
    assert.deepEqual(calls, ["all"]);
});

test("nothing hidden: add is offered but off; the Options button cannot be hidden", () => {
    const {act} = recorder();
    const items = toolbarMenuItems(CORE_PANEL_IDS.options, choices, [], act);
    assert.equal(items[0].disabled, true);
    assert.equal(items[1].disabled, true);
    assert.deepEqual(items[1].items, []);
});
