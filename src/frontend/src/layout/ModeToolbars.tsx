// Core's own mode toolbars: ready-made content for a shell mode's toolbar slot
// (`UiShellMode.toolbars`, drawn by `ShellModeToolbar`), or mounted directly in
// a shell's own chrome. Each is built over core commands and stores, so it
// shows what the palette, the menus and the Simulation panel show, and a fix
// to one reaches all.
//
//   playback        play / pause, stop, step, the step slider, the period and the deformation scale
//   section         section planes: one per axis, on / off, flip, the offset slider, remove
//   representation  edges, an FEA result's undeformed outline, element edges and colours, node / element number labels
//   colorBy         colour the scene by a property (an FEA section / material / thickness, the models), and reset
//   view            Default / Transparent picker, any mode that lists it (plates/solids ~30% opaque,
//                   beams/stiffeners/girders and an FEA model's beam-solid mesh stay opaque)
//   build           the procedural builder: model name and revision, undo / redo, compile, commit, close,
//                   and the tools: placement (cell, loft, opening and equipment with their type pickers),
//                   the move / rotate / resize gizmos, the view (topology / simulation / detail, result over
//                   or beside the topology); each part is a component of its own too
//
// Core has no scene-wide wireframe or annotation (measure, label, markup) tools to put in a
// toolbar; there is no group for them.

import React from "react";
import {useShallow} from "zustand/react/shallow";

import {sessionResultNSteps, useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useModelState} from "@/state/modelState";
import {useOptionsStore} from "@/state/optionsStore";
import {useSectionStore} from "@/state/sectionStore";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {sectionAxis, sectionConstant} from "@/utils/scene/sectionOffset";
import {activeViewport} from "@/viewport/api/viewportApi";
import {useNativeViewport} from "@/viewport/native/nativeModel";
import {hasEmbeddedDoc, useCellBuilderStore} from "@/state/cellBuilderStore";
import {isSequenceModel, SEQUENCE_REPLAY_REFUSAL} from "@/state/animation/sequenceModel";
import {useColorByStore} from "@/state/colorByStore";
import {useLabelsStore} from "@/state/labelsStore";
import {useLineageStore} from "@/state/lineageStore";
import {typePickerItems} from "@/utils/cellbuilder/ports";
import {
  applyColorBy,
  colorBySources,
  colorBySourcesVersion,
  resetColorBy,
  subscribeColorBySources,
} from "@/utils/scene/colorBy";
import {setResultScale, setResultStep} from "@/utils/scene/fea/playbackActions";
import {setTopologyViewMode} from "@/utils/scene/topologyTransparentView";
import {useTopologyViewStore, type TopologyViewMode} from "@/state/topologyViewStore";
import {useKindVisibilityStore} from "@/state/kindVisibilityStore";
import {registeredVisibilityKinds} from "@/state/cellbuilder/refsSlice";
import {isKindVisible, kindToggles} from "@/utils/cellbuilder/kindVisibility";
// The eye glyphs (components/icons), not commandIcons.tsx's own `ViewIcon` (a camera-view cube):
// renamed on import so the two never get confused at a call site.
import ShowKindOnIcon from "@/components/icons/ViewIcon";
import ShowKindOffIcon from "@/components/icons/ViewOffIcon";

import {CORE_COMMAND_IDS as ID} from "./coreCommandIds";
import {PauseIcon, PlayIcon} from "./commandIcons";
import {CommandButton, COMMAND_BUTTON, COMMAND_BUTTON_ON, type CommandButtonProps} from "./CommandButton";
import {SectionPositionInput} from "./SectionPositionInput";
import {SplitButton, type SplitButtonItem} from "./SplitButton";
import {workingPlane} from "./coreCommands";
import {CORE_MODE_TOOLBAR_IDS, type CoreModeToolbarId} from "./shellModes";

export {CommandButton};
export type {CommandButtonProps};

const BAR = "flex items-center gap-0.5 text-xs";
const FIELD = "h-6 rounded-sm bg-white px-1 text-black";
const DIVIDER = <span aria-hidden="true" className="mx-1 h-4 w-px bg-white/20" />;

/** Play / pause, stop, step back and forward, the step slider, the period and the deformation scale of a result. */
export function PlaybackToolbar({className = BAR}: {className?: string}) {
  const playing = useFeaAnimationStore((s) => s.isPlaying);
  const active = useFeaAnimationStore((s) => s.sessionActive);
  const stepIndex = useFeaAnimationStore((s) => s.stepIndex);
  const nSteps = useFeaAnimationStore((s) => s.nSteps);
  const manifest = useFeaAnimationStore((s) => s.manifest);
  const timeHistory = useFeaAnimationStore((s) => s.timeHistory);
  const period = useFeaAnimationStore((s) => s.period);
  const setPeriod = useFeaAnimationStore((s) => s.setPeriod);
  const scale = useFeaAnimationStore((s) => s.scaleFactor);
  // Shown while an active session's RESULT has more than one step, whatever "Colour by" is
  // currently painted -- never hidden just because a property field (material/section/
  // thickness, always a single step) happens to be the one on screen. The slider's own
  // value/max still follow the LIVE field (`nSteps`): a property field disables it (nothing to
  // step through right now) rather than making it vanish and reappear on every colour-by pick.
  const resultHasSteps = active && sessionResultNSteps(manifest) > 1;
  return (
    <div className={className} role="group" aria-label="Result playback" data-mode-toolbar="playback">
      <CommandButton id={ID.stepBack} />
      <CommandButton id={ID.playPause} icon={playing ? PauseIcon : PlayIcon} label={playing ? "Pause results" : "Play results"} pressed={playing} />
      <CommandButton id={ID.stopResults} />
      <CommandButton id={ID.stepForward} />
      {resultHasSteps && (
        <>
          <input
            type="range"
            className="mx-1 w-32"
            min={0}
            max={Math.max(0, nSteps - 1)}
            step={1}
            value={Math.min(stepIndex, Math.max(0, nSteps - 1))}
            disabled={nSteps <= 1}
            aria-label="Result step"
            onChange={(e) => setResultStep(Number(e.target.value))}
          />
          <span className="min-w-12 tabular-nums" data-playback-step="">
            {Math.min(stepIndex, Math.max(0, nSteps - 1)) + 1} / {nSteps}
          </span>
        </>
      )}
      {/* A time history plays its own time axis; only a mode shape or a static step oscillates, so only it has a period. */}
      {active && !timeHistory && (
        <label className="ml-1 flex items-center gap-1" title="Seconds per oscillation when playing">
          Period
          <input
            type="number"
            className={`${FIELD} w-14`}
            min={0.1}
            step={0.5}
            value={period}
            aria-label="Oscillation period in seconds"
            onChange={(e) => setPeriod(parseFloat(e.target.value))}
          />
        </label>
      )}
      {active && (
        <label className="ml-1 flex items-center gap-1" title="Deformation scale">
          Scale
          <input
            type="number"
            className={`${FIELD} w-16`}
            min={0}
            step="any"
            value={scale}
            aria-label="Deformation scale"
            onChange={(e) => setResultScale(parseFloat(e.target.value))}
          />
        </label>
      )}
    </div>
  );
}

const AXIS_LABELS = ["X", "Y", "Z"] as const;

/** Section planes: one per axis, on / off, flip, the gizmo, the position along the axis (slid or
 *  typed, in model coordinates: utils/scene/sectionOffset), remove all. */
export function SectionToolbar({className = BAR}: {className?: string}) {
  // Re-render only when planes or activeId change (plus model bounds/placement).
  useSectionStore(useShallow((s) => ({planes: s.planes, activeId: s.activeId})));
  useModelState((s) => s.boundingBox);
  useNativeViewport((s) => s.model);
  const shift = useSceneFrameStore((s) => s.offset);
  const bounds = activeViewport()?.modelBounds() ?? null;
  const plane = workingPlane();
  const at = sectionAxis(plane, bounds, shift);
  const {position, lo, hi} = at;
  const span = hi - lo;
  const moveTo = (v: number) => plane && useSectionStore.getState().setConstant(plane.id, sectionConstant(at, v, shift));
  return (
    <div className={className} role="group" aria-label="Section plane" data-mode-toolbar="section">
      {([ID.sectionX, ID.sectionY, ID.sectionZ] as const).map((id) => (
        <CommandButton key={id} id={id}>
          <span className="ml-0.5 font-semibold">{id.slice(-1).toUpperCase()}</span>
        </CommandButton>
      ))}
      {DIVIDER}
      <CommandButton id={ID.sectionToggle} />
      <CommandButton id={ID.sectionFlip} />
      <CommandButton id={ID.sectionGizmo} />
      <CommandButton id={ID.sectionCaps} />
      {plane && bounds && span > 0 && (
        <>
          <input
            type="range"
            className="mx-1 w-32"
            min={lo}
            max={hi}
            step={span / 500}
            value={Math.min(hi, Math.max(lo, position))}
            aria-label={`Section plane ${plane.label} offset`}
            onChange={(e) => moveTo(Number(e.target.value))}
          />
          <SectionPositionInput position={position} axisLabel={AXIS_LABELS[at.axis]} className={`${FIELD} w-16`} onCommit={moveTo} />
        </>
      )}
      <CommandButton id={ID.sectionClear} />
    </div>
  );
}

/** How the model is drawn: geometry edges, and a loaded FEA result's undeformed outline, element edges and colours. */
export function RepresentationToolbar({className = BAR}: {className?: string}) {
  // Re-render when any of what the buttons show changes.
  useOptionsStore((s) => s.showEdges);
  useFeaAnimationStore((s) => `${s.sessionActive}${s.showUndeformed}${s.elementEdgesVisible}${s.resultColorsVisible}${s.warpEnabled}`);
  useLabelsStore((s) => `${s.nodes}${s.elements}${s.values}`);
  return (
    <div className={className} role="group" aria-label="Representation" data-mode-toolbar="representation">
      <CommandButton id={ID.edges} />
      <CommandButton id={ID.feaToggleContextWireframe} />
      {DIVIDER}
      <CommandButton id={ID.feaToggleResultColors} />
      <CommandButton id={ID.feaToggleElementEdges} />
      <CommandButton id={ID.feaToggleUndeformed} />
      <CommandButton id={ID.warp} />
      {DIVIDER}
      <CommandButton id={ID.labelsNodes} />
      <CommandButton id={ID.labelsElements} />
      <CommandButton id={ID.labelsValues} />
    </div>
  );
}

/**
 * Colour the scene by a property: a picker over what the scene can be coloured by now (an FEA
 * result's section, material and thickness; the loaded models; sources a plugin registers), and
 * a reset. The legend is the colour legend's (an FEA property) or `ColorByLegend` (the rest).
 */
export function ColorByToolbar({className = BAR}: {className?: string}) {
  React.useSyncExternalStore(subscribeColorBySources, colorBySourcesVersion, colorBySourcesVersion);
  const active = useColorByStore((s) => s.activeId);
  // Re-read the sources when a result loads or models come and go.
  useFeaAnimationStore((s) => `${s.sessionActive}${s.manifest ? s.manifest.fields.length : 0}`);
  // ...and when a design (CAD/procedural) model's own metadata lands or a model loads/unloads --
  // `designPropertyFields()`/`colorBySources()` (colorBy.ts) read `useLineageStore`'s `entries`
  // (a NEW Map identity each register/unregister -- see lineageStore.ts's own `set`) and
  // `loadedSourceNames` (ditto, modelState.ts) directly, as plain function calls, not as a
  // subscribed selector -- so without these two lines a model that compiles/loads while this
  // toolbar is already mounted (the builder's own "Topology Output" case, as opposed to a fresh
  // page load that mounts AFTER a startup model is already in the scene) never re-rendered the
  // dropdown: the FEA-session subscription above fires on an FEA result, not on an ordinary
  // design-only compile, and `registerLineageFromExtension`'s own registration is the ONLY place
  // that actually populates what `designObjectMetas()` reads. "Nothing to colour by" stuck that
  // way until some UNRELATED state change (switching mode, opening the FEA picker) happened to
  // force a re-render.
  useLineageStore((s) => s.entries);
  useModelState((s) => s.loadedSourceNames);
  const sources = colorBySources();
  return (
    <div className={className} role="group" aria-label="Colour by" data-mode-toolbar="colorBy">
      <label className="flex items-center gap-1" title="Colour the scene by a property">
        Colour by
        <select
          className={`${FIELD} max-w-40`}
          aria-label="Colour by"
          value={active ?? ""}
          disabled={!sources.length}
          onChange={(e) => void (e.target.value ? applyColorBy(e.target.value) : resetColorBy())}
        >
          <option value="">{sources.length ? "None" : "Nothing to colour by"}</option>
          {sources.map((s) => (
            <option key={s.id} value={s.id}>
              {s.label}
            </option>
          ))}
        </select>
      </label>
      <CommandButton id={ID.colorByReset} />
    </div>
  );
}

/**
 * The "View" picker -- Default (as always) or Transparent (plates, solids and an FEA model's
 * shells/plates drawn ~30% opaque in their own colour, edges still drawn; a design model's
 * beams/stiffeners/girders and an FEA model's beam-solid mesh stay opaque; restorable to Default
 * with one pick). One shared setting (`useTopologyViewStore`) across every mode that offers it --
 * Topology Output, Fem > Model/Results, and a plugin mode. `setTopologyViewMode`
 * both moves the store and applies it to the loaded meshes, the one path this `<select>` and
 * `ID.topologyTransparentView` (the palette/menu toggle) both go through.
 */
export function ViewToolbar({className = BAR}: {className?: string}) {
  const mode = useTopologyViewStore((s) => s.mode);
  return (
    <div className={className} role="group" aria-label="View" data-mode-toolbar="view">
      <label className="flex items-center gap-1" title="Default, or Transparent: plates and solids drawn see-through, beams/stiffeners/girders stay solid">
        View
        <select
          className={`${FIELD} max-w-32`}
          aria-label="View"
          value={mode}
          onChange={(e) => setTopologyViewMode(e.target.value as TopologyViewMode)}
        >
          <option value="default">Default</option>
          <option value="transparent">Transparent</option>
        </select>
      </label>
    </div>
  );
}

/**
 * The mass-and-COG overview's toggle (`ID.massOverlay`): the top-right overlay (total mass, COG,
 * the per-category breakdown, each with its own include tick) and a COG marker, for whichever mode
 * lists this toolbar -- Topology Output and Fem > Model/Results share it, same as `view` above.
 */
export function MassToolbar({className = BAR}: {className?: string}) {
  return (
    <div className={className} role="group" aria-label="Mass" data-mode-toolbar="mass">
      <CommandButton id={ID.massOverlay}>
        <span className="ml-0.5">Mass</span>
      </CommandButton>
    </div>
  );
}

/** The label of the type `slug` among `types`, null when none is picked (or the pick is gone from the list). */
function pickedTypeLabel(types: {slug: string; name: string; origin: string}[], slug: string | null): string | null {
  return typePickerItems(types).find((t) => t.slug === slug)?.label ?? null;
}

/**
 * Placement: add a cell, a loft member, an opening or a piece of equipment. The last two are split
 * buttons: the caret picks the type, the main half places the type picked last (and opens the picker
 * while none is picked yet). Equipment's picker also seats a piece onto or into an existing cell.
 */
export function BuilderPlacementTools() {
  const {openingTypes, equipmentTypes, selectedOpeningType, selectedEquipmentType, hasCells} = useCellBuilderStore(
    useShallow((s) => ({
      openingTypes: s.openingTypes,
      equipmentTypes: s.equipmentTypes,
      selectedOpeningType: s.selectedOpeningType,
      selectedEquipmentType: s.selectedEquipmentType,
      hasCells: Object.values(s.cells).some((c) => c.kind === "cell"),
    })),
  );
  // Also subscribe to mode/active so command buttons reflect active placement tool.
  useCellBuilderStore((s) => `${s.active?.modelId ?? ""}|${s.mode}`);
  const s = useCellBuilderStore.getState();
  const opening: SplitButtonItem[] = openingTypes.length
    ? typePickerItems(openingTypes).map((t) => ({
        key: t.key,
        label: t.label,
        onClick: () => {
          s.setSelectedOpeningType(t.slug);
          s.setMode("add-opening");
        },
      }))
    : [{key: "none", label: "No opening types", disabled: true, onClick: () => {}}];
  const equipment: SplitButtonItem[] = [
    ...(equipmentTypes.length
      ? typePickerItems(equipmentTypes).map((t) => ({
          key: t.key,
          label: t.label,
          title: "Place this type at the cursor",
          onClick: () => {
            s.setSelectedEquipmentType(t.slug);
            s.setMode("add-equipment");
          },
        }))
      : [{key: "none", label: "No equipment types", disabled: true, onClick: () => {}}]),
    {
      key: "insert",
      label: "Insert onto/into cell…",
      separatorBefore: true,
      disabled: !hasCells || equipmentTypes.length === 0,
      title: hasCells ? "Seat the picked type on a cell's floor or roof, centred on its footprint" : "Add a cell first",
      onClick: () => {
        // The insert flow builds the picked type; the first when none is picked yet.
        if (!s.selectedEquipmentType && s.equipmentTypes[0]) s.setSelectedEquipmentType(s.equipmentTypes[0].slug);
        s.openInsertMenu(240, 120, null);
      },
    },
  ];
  return (
    <div className={BAR} role="group" aria-label="Place" data-builder-tools="place">
      <CommandButton id={ID.builderAddCell} />
      <CommandButton id={ID.builderAddLoft} />
      <SplitButton
        id={ID.builderAddOpening}
        items={opening}
        chosen={pickedTypeLabel(openingTypes, selectedOpeningType)}
        menuHeader={<span className="font-medium text-gray-200">Opening type</span>}
      />
      <SplitButton
        id={ID.builderAddEquipment}
        items={equipment}
        chosen={pickedTypeLabel(equipmentTypes, selectedEquipmentType)}
        menuHeader={<span className="font-medium text-gray-200">Equipment type</span>}
      />
    </div>
  );
}

/** The move, rotate and resize gizmos on the selected component (the G, R and S keys). */
export function BuilderGizmoTools() {
  useCellBuilderStore((s) => `${s.gizmoMode}|${s.selection?.cellId ?? ""}`);
  return (
    <div className={BAR} role="group" aria-label="Gizmos" data-builder-tools="gizmo">
      <CommandButton id={ID.builderTranslate} />
      <CommandButton id={ID.builderRotate} />
      <CommandButton id={ID.builderResize} />
    </div>
  );
}

/** What the builder shows: the topology, the simulation or the detail model; the result over or beside the topology. */
export function BuilderViewTools() {
  useCellBuilderStore((s) => `${s.repMode}|${s.superimpose}|${s.sideBySide}|${s.active?.modelId ?? ""}`);
  return (
    <div className={BAR} role="group" aria-label="Model view" data-builder-tools="view">
      <CommandButton id={ID.builderRepTopology}>
        <span className="ml-1">Topology</span>
      </CommandButton>
      <CommandButton id={ID.builderRepSimulation}>
        <span className="ml-1">Sim</span>
      </CommandButton>
      <CommandButton id={ID.builderRepDetail}>
        <span className="ml-1">Detail</span>
      </CommandButton>
      <CommandButton id={ID.builderSuperimpose} />
      <CommandButton id={ID.builderSideBySide} />
    </div>
  );
}

/**
 * Topology Input's per-kind "Show" toggles (Spaces, Equipment, Openings; a plugin's own ref
 * kinds too, Loads/Supports/Modifications in the Docked UI, when it has opted in --
 * `BuilderRefProvider.visibilityKind`). One icon toggle button per kind the builder actually
 * draws right now (`kindToggles`'s own rule: a model with none of a kind offers no button for
 * it), each on by default. Independent of Hide/Unhide all: a kind toggle only ever changes
 * `kindVisibilityStore`, never the per-item hidden set, and vice versa.
 */
export function BuilderShowTools() {
  const {cells, refs} = useCellBuilderStore(useShallow((s) => ({cells: s.cells, refs: s.refs})));
  const kindVisibility = useKindVisibilityStore((s) => s.kindVisibility);
  const toggles = React.useMemo(
    () => kindToggles(cells, Object.values(refs), registeredVisibilityKinds()),
    [cells, refs],
  );
  if (!toggles.length) return null;
  return (
    <div className={BAR} role="group" aria-label="Show" data-builder-tools="show">
      {toggles.map(({key, label}) => {
        const on = isKindVisible(kindVisibility, key);
        return (
          <button
            key={key}
            type="button"
            className={`${COMMAND_BUTTON} ${on ? COMMAND_BUTTON_ON : ""}`}
            aria-label={`Show ${label}`}
            aria-pressed={on}
            title={on ? `Hide ${label} in 3D (still listed, and still built)` : `Show ${label} in 3D again`}
            data-show-kind={key}
            onClick={() => useKindVisibilityStore.getState().setKindVisible(key, !on)}
          >
            {on ? <ShowKindOnIcon /> : <ShowKindOffIcon />}
            <span className="ml-1">{label}</span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * The procedural builder: which model is open and whether it has unsaved changes, undo / redo, compile
 * (on the server, forced, in the browser), commit, and closing the model. Each button is a core command,
 * greyed with its reason when the model is read-only, the connection cannot compile, or there is nothing to do.
 */
export function BuilderToolbar({className = BAR}: {className?: string}) {
  const {active, dirty, compileStatus, committing, loaded} = useCellBuilderStore(
    useShallow((s) => ({
      active: s.active,
      dirty: s.dirty,
      compileStatus: s.compileJob?.status ?? "",
      committing: s.committing,
      loaded: s.active !== null || hasEmbeddedDoc(s),
    })),
  );
  // Undo/redo disabled state depends on past/future length.
  useCellBuilderStore((s) => `${s.past.length}|${s.future.length}`);
  return (
    <div className={className} role="group" aria-label="Procedural builder" data-mode-toolbar="build">
      <span className="mr-1 max-w-48 truncate font-semibold" data-builder-model="" title={active?.modelId ?? undefined}>
        {active ? `${active.name} r${active.revision}` : loaded ? "Model from the scene (read-only)" : "No procedural model"}
      </span>
      {isSequenceModel(active) ? (
        <span className="mr-1 whitespace-nowrap text-lime-400" data-builder-replaying="" title={SEQUENCE_REPLAY_REFUSAL}>
          replaying, read-only
        </span>
      ) : dirty && (
        <span className="mr-1 whitespace-nowrap text-amber-400" data-builder-dirty="">
          unsaved
        </span>
      )}
      <CommandButton id={ID.builderNew}>
        {!loaded && <span className="ml-1">New model</span>}
      </CommandButton>
      <CommandButton id={ID.builderUndo} />
      <CommandButton id={ID.builderRedo} />
      {DIVIDER}
      <CommandButton id={ID.builderCompile}>
        <span className="ml-1">{compileStatus === "queued" || compileStatus === "running" ? "Compiling…" : "Compile"}</span>
      </CommandButton>
      <CommandButton id={ID.builderCompileBrowser} label="Compile in browser (WASM)" />
      <CommandButton id={ID.builderCommit}>
        <span className="ml-1">{committing ? "Committing…" : "Commit"}</span>
      </CommandButton>
      {DIVIDER}
      <CommandButton id={ID.builderClose} />
      {loaded && (
        <>
          {DIVIDER}
          <BuilderPlacementTools />
          {DIVIDER}
          <BuilderGizmoTools />
          {DIVIDER}
          <BuilderViewTools />
          {DIVIDER}
          <BuilderShowTools />
        </>
      )}
    </div>
  );
}

/** Core's mode toolbars by id: what `UiShellMode.toolbars` names. */
export const CORE_MODE_TOOLBARS: Readonly<Record<CoreModeToolbarId, React.FC>> = {
  build: () => <BuilderToolbar />,
  playback: () => <PlaybackToolbar />,
  section: () => <SectionToolbar />,
  representation: () => <RepresentationToolbar />,
  colorBy: () => <ColorByToolbar />,
  view: () => <ViewToolbar />,
  mass: () => <MassToolbar />,
};

/** The core toolbars named by `ids`, in that order, a divider between; an unknown id is skipped. */
export function CoreModeToolbars({ids}: {ids: readonly string[]}) {
  const known = ids.filter((id): id is CoreModeToolbarId => (CORE_MODE_TOOLBAR_IDS as readonly string[]).includes(id));
  if (!known.length) return null;
  return (
    <div className={BAR} data-mode-toolbars="">
      {known.map((id, i) => {
        const Toolbar = CORE_MODE_TOOLBARS[id];
        return (
          <React.Fragment key={id}>
            {i > 0 && DIVIDER}
            <Toolbar />
          </React.Fragment>
        );
      })}
    </div>
  );
}
