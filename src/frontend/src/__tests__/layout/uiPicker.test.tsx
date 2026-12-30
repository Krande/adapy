// One list of user interfaces, wherever one is picked: core's own UI once per layout (Classic,
// Minimal) and every other shell. What a pick stores, when it reloads and with which address, the
// button in both layouts, the phone's rows, the Options select and the palette's commands.

import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const F = await import("@/layout/presets/presetFlag");
const U = await import("@/plugins/uiShells");
const Ui = await import("@/layout/uiChoices");
const {UiPicker, uiChoiceTitle, uiPickerItems} = await import("@/layout/UiPicker");
const {UiShellSwitcher} = await import("@/plugins/UiShellSwitcher");
const {getCommand, runCommand} = await import("@/layout/commands");
const {registerCoreCommands} = await import("@/layout/coreCommands");
const {uiShellCommandId} = await import("@/layout/coreCommandIds");
type MiniNode = import("../fixtures/miniDom").MiniNode;

const loc = window.location as unknown as {href: string; search: string; replace: (u: string) => void};
const before = {href: loc.href, search: loc.search, replace: loc.replace};
let went: string[] = [];

function at(href: string): void {
  loc.href = href;
  loc.search = new URL(href).search;
  F.resetStartupPreset();
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  U.resetUiShells();
  U.registerUiShell({id: U.CORE_UI_SHELL_ID, label: "Classic"}, "core");
  U.registerUiShell({id: "desk", label: "Desk"}, "core");
  went = [];
  loc.replace = (u) => void went.push(u);
  at("http://localhost/");
});

afterEach(() => {
  Object.assign(loc, before);
  F.resetStartupPreset();
  U.resetUiShells();
  localStorage.clear();
  sessionStorage.clear();
});

const key = (label: string) => Ui.listUiChoices().find((c) => c.label === label)!.key;

test("the list has Classic and Minimal for core's own UI, then the other shells", () => {
  assert.deepEqual(Ui.listUiChoices().map((c) => c.label), ["Classic", "Minimal", "Desk"]);
  assert.equal(Ui.activeUiChoiceKey(), U.CORE_UI_SHELL_ID);
  at("http://localhost/?preset=minimal");
  assert.equal(Ui.activeUiChoiceKey(), Ui.MINIMAL_UI_KEY);
});

test("Classic to Minimal and back: stored, and a reload that brings the models back and keeps the rest of the address", () => {
  at("http://localhost/?file=a.ifc&ui=core&preset=classic");
  Ui.pickUiChoice(key("Minimal"), "switcher");
  assert.equal(localStorage.getItem(F.PRESET_STORAGE_KEY), "minimal");
  assert.equal(localStorage.getItem(U.UI_SHELL_STORAGE_KEY), "core");
  assert.deepEqual(went, ["http://localhost/?file=a.ifc"], "nothing in the address outranks the pick");
  assert.equal(sessionStorage.getItem(U.UI_SHELL_SWITCH_RELOAD_KEY), "1");

  at("http://localhost/?file=a.ifc");
  assert.equal(Ui.activeUiChoiceKey(), Ui.MINIMAL_UI_KEY, "the next page shows it");
  Ui.pickUiChoice(key("Classic"), "switcher");
  assert.equal(localStorage.getItem(F.PRESET_STORAGE_KEY), "classic");
  assert.equal(went.length, 2);
});

test("the interface on screen and an unknown one change nothing", () => {
  Ui.pickUiChoice(key("Classic"), "switcher");
  Ui.pickUiChoice("gone", "switcher");
  assert.deepEqual(went, []);
  assert.equal(localStorage.length, 0);
});

test("where nothing can be stored, the address carries the pick", () => {
  const set = localStorage.setItem;
  try {
    localStorage.setItem = () => {
      throw new Error("denied");
    };
    Ui.pickUiChoice(key("Minimal"), "switcher");
  } finally {
    localStorage.setItem = set;
  }
  assert.deepEqual(went, ["http://localhost/?preset=minimal"]);
});

test("from another shell: the layout the page was opened with comes in place, named in the notice; the other one reloads", () => {
  localStorage.setItem(U.UI_SHELL_STORAGE_KEY, "desk");
  at("http://localhost/?preset=minimal");
  const off = U.setUiShellSwitchHost(() => true);
  const said: string[] = [];
  const quiet = U.onUiShellSwitchNotice((n) => void said.push(n.toLabel));
  try {
    assert.equal(Ui.activeUiChoiceKey(), "desk");
    Ui.pickUiChoice(key("Minimal"), "switcher");
    assert.deepEqual([went.length, Ui.activeUiChoiceKey(), said], [0, Ui.MINIMAL_UI_KEY, ["Minimal"]]);
    Ui.pickUiChoice("desk", "switcher");
    Ui.pickUiChoice(key("Classic"), "switcher");
    assert.equal(went.length, 1);
  } finally {
    quiet();
    off();
  }
});

test("a row says that it reloads the page only where it does", () => {
  const title = (label: string) => uiChoiceTitle(Ui.listUiChoices().find((c) => c.label === label)!);
  assert.match(title("Minimal"), /Reloads the page\.$/);
  assert.doesNotMatch(title("Classic"), /Reloads/);
  assert.deepEqual(uiPickerItems(Ui.listUiChoices(), "core").map((i) => i.label), ["Classic", "Minimal", "Desk"]);
});

test("the palette has a command per interface, the one on screen ticked", () => {
  registerCoreCommands();
  const cmd = getCommand(uiShellCommandId(Ui.MINIMAL_UI_KEY))!;
  assert.equal(cmd.label, "Minimal");
  assert.equal(cmd.checked!(), false);
  assert.equal(getCommand(uiShellCommandId("core"))!.checked!(), true);
  runCommand(cmd.id);
  assert.equal(went.length, 1);
});

async function mounted(el: React.ReactElement, run: (all: () => MiniNode[]) => Promise<void> | void): Promise<void> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const walk = (n: MiniNode): MiniNode[] => [n, ...[...((n.childNodes as unknown as MiniNode[]) ?? [])].flatMap(walk)];
  try {
    await act(async () => root.render(el));
    await run(() => walk(document.body as unknown as MiniNode).filter((n) => n.nodeType === 1));
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
}
const attr = (n: MiniNode, a: string) => (n as unknown as Element).getAttribute(a);

test("the button names the interface on screen and opens the list", async () => {
  await mounted(<UiPicker testId="pick" className={() => ""}>{(label) => label}</UiPicker>, async (all) => {
    const button = () => all().find((n) => attr(n, "data-testid") === "pick")!;
    assert.equal(attr(button(), "aria-label"), "User interface: Classic");
    assert.equal(attr(button(), "aria-expanded"), "false");
    assert.equal(all().some((n) => attr(n, "role") === "menu"), false);
    const props = (button() as unknown as Record<string, {onClick: () => void}>)[Object.keys(button()).find((k) => k.startsWith("__reactProps"))!];
    await act(async () => props.onClick());
    assert.equal(attr(button(), "aria-expanded"), "true");
    assert.equal(all().some((n) => attr(n, "role") === "menu"), true);
  });
});

test("the Options select lists the same interfaces", async () => {
  await mounted(<UiShellSwitcher />, (all) => {
    assert.deepEqual(all().filter((n) => (n as unknown as Element).tagName === "OPTION").map((n) => (n as unknown as Element).textContent), ["Classic", "Minimal", "Desk"]);
  });
});
