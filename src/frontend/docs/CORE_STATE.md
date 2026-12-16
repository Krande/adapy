# Core state and events: `@/viewer-core/state`

## What this is

An element (a status chip, a panel, a HUD over the 3D view), a feature plugin, a UI shell or a
guided tour needs to know what is selected, what is loaded, which result step is on screen, and
when the user did something. Core keeps all of that in about fifty zustand stores. Their shapes
are internal: they get split, renamed and merged as core changes, and an out-of-tree reader has
no warning before it breaks.

`@/viewer-core/state` is the contract instead. It has three parts:

* **Read-only snapshots**, one per topic, as React hooks and as plain getters.
* **A typed event bus** for "something happened": `events.on` / `off` / `once`.
* **`core`**, which puts all of the above on one object, plus `core.run(id)` to run a command.

Nothing on this entry changes state. To change something, run a command (`core.run`,
`runCommand`), so the change shows in the palette, the menus, the undo history and
`command.ran` like any other.

## Snapshots

| Topic | Hook | Getter | Shape |
|---|---|---|---|
| selection | `useSelection()` | `getSelection()` | `CoreSelection`: the window mirror's `SelectionSnapshot` (`name`, `selectedNodeId`, `faceIndex`, `clickCoordinate`, `clickedFace`, `jsonData`, `fileName`, `rangeCount`, `parentName`) plus `count` |
| models | `useModels()` | `getModels()` | `CoreModels`: `sourceNames` (load order), `count`, `current` |
| visibility | `useVisibility()` | `getVisibility()` | `CoreVisibility`: `version` (moves on every hide / show), `anyHidden` (`null` when the viewport cannot say) |
| tool | `useActiveTool()` | `getActiveTool()` | `CoreActiveTool`: `id` (`"select"`, `"measure.distance"`, ...), `kind` (`"select"` / `"measure"`), `measureTool` |
| section | `useSection()` | `getSection()` | `CoreSection`: `planes` (`{id, label, normal, constant, enabled}`), `enabledCount`, `activeId`, `gizmoVisible`, `capsVisible` |
| result | `useResult()` | `getResult()` | `CoreResult`: `active`, `sourceName`, `manifest`, `field`, `fieldName`, `reduction`, `stepIndex`, `stepCount`, `colormap`, `contour`, `layer`, `ipReduction`, `colorsVisible`, `pointMarkersVisible`, `scopeLabel`, and `legend` (`visible`, `min`, `max`, `tickCount`, `palette`, `pluginScale`) |
| scope | `useScope()` | `getScope()` | `CoreScope`: `current` (`{kind, id, name}`), `urlPart` (`"shared"`, `"project:<id>"`, ...), `available` |

The rules for every snapshot:

* **Frozen plain data.** It holds no store, no store action and no three.js object, and writing to
  it throws in strict mode.
* **Stable identity.** A getter returns the same object until something the snapshot holds
  changes. A hook re-renders only on a real change, and it cannot start the "selector returns a
  fresh object" render loop. Something the snapshot does not hold, such as the deformation factor
  moving every frame during playback, does not produce a new object.
* **The getters work outside React**, for example in a command, an event listener or a tour step.

## Events

```ts
import { events } from "@/viewer-core/state";

const off = events.on("measure.completed", ({ tool, points }) => { /* ... */ });
events.once("model.loaded", ({ sourceName }) => { /* ... */ });
off(); // or events.off(name, listener)
```

| Event | Payload | Emitted from (one place each) |
|---|---|---|
| `selection.changed` | `{count, primary: {model, id} \| null}` | `viewport/api/viewportApi.ts`: the active viewport's selection listener, and a viewport taking another's place |
| `model.loaded` | `{sourceName, count}` | `state/modelState.ts`: the store subscription, once for each source name added to `loadedSourceNames` |
| `visibility.changed` | `{version, anyHidden}` | `state/visibilityStore.ts`: `bump()`, coalesced to one event per task however many meshes changed |
| `tool.changed` | `{id, previous}` | `state/measureStore.ts`: the store subscription, when `tool` changes |
| `measure.completed` | `{id, tool, points: [x, y, z][]}` (model coordinates) | `state/measureStore.ts`: the store subscription, for each new measurement |
| `section.changed` | `{count, enabled, activeId}` | `state/sectionStore.ts`: the store subscription (add, remove, move, flip, toggle, active plane) |
| `result.step` | `{sourceName, fieldName, stepIndex, stepCount}` | `state/feaAnimationStore.ts`: the store subscription, while a result is shown |
| `element.placed` | `{elementId, variant, placement}` | Declared only. The element layout API will emit it. |
| `command.ran` | `{id, source}` | `layout/commands.ts`: `runCommand` and `runListedCommand`, after a run that did not throw |

`source` is one of `"palette"`, `"menu"`, `"toolbar"`, `"rail"`, `"radial"`, `"shortcut"`,
`"element"`, `"mirror"` or `"api"`. `"api"` means the caller did not say.

Each event is emitted from the state it reports, not from a button. It therefore fires the same
whichever shell, menu, key, panel, pop-out or undo step caused the change. The tests run each
event's action through the classic UI and through the Desktop UI
(`src/__tests__/coreState/coreEvents.test.tsx`).

Payloads are small: counts, ids and names. Nothing in a payload grows with the model. If a listener
needs more, it reads the matching snapshot (`getSelection()`, `getResult()`, ...). A listener that
throws is logged and does not stop the other listeners. When nobody is listening to an event, its
payload is never built.

## Stability: what is versioned

Everything this entry exports is versioned with `VIEWER_CORE_API_VERSION`. The entry was added in
1.50.0, and `PLUGIN_API_VERSION` moves with it. A plugin that uses the entry declares
`coreApiRange: ">=1.50 <2.0"`.

* **Minor (additive):** a new topic, a new event, a new field on a snapshot or a payload, or a new
  `CommandSource`.
* **Major (breaking):** removing or renaming a topic, an event or a field, or changing what a field
  means or its type.
* **Not part of the contract:** which stores back a topic, and where an event is emitted. Both may
  change with no version bump.

The fence test (`src/__tests__/plugins/viewerCoreFacade.test.ts`) checks three things. The entry
publishes every hook, getter, the bus and `core`. It has no setters, emitters or stores. And the
example plugin and the ported core pieces (`ColorLegend.tsx`, `SelectionStatusItem.tsx`) import no
raw store.

## Example: a selection-count chip

`packages/plugins/element-demo` is the complete example. It is dormant unless you enable it with
`?plugins=element-demo`. The core of it:

```tsx
import React from "react";
import { registerPlugin, registerViewportOverlay } from "@/viewer-core";
import { core } from "@/viewer-core/state";

const Chip: React.FC = () => {
  const { count } = core.useSelection(); // a stable snapshot, not a raw store
  if (!count) return null;
  return <button onClick={() => core.run("core:clear-selection")}>{count} selected</button>;
};

export function register(): void {
  registerPlugin({ id: "my-plugin", version: "0.1.0", coreApiRange: ">=1.50 <2.0", schemaVersion: 1 });
  registerViewportOverlay({ id: "my-plugin:count", anchor: "bottom-left", render: () => <Chip /> }, "my-plugin");
  core.events.on("selection.changed", ({ count }) => console.debug(`${count} selected`));
}
```

The chip reads the selection only through the snapshot, acts only through a command (reported as
`command.ran` with source `"element"`), and is placed through the overlay registry, which both the
classic and the Desktop UI draw. Once the element contract (`defineElement`) lands, the same chip
will be declared as an element instead of registered as an overlay by hand.
