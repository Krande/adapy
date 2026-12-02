// A plugin's own world-space 3D annotation lines with labels (e.g. the Docked UI's input grid
// lines and the spacing between them): the plugin states WHAT to draw (`lines()`, pulled fresh
// on every redraw so the plugin's own data can change between redraws without core knowing its
// shape) and WHEN (`when()`, re-checked on every actual render frame so a mode switch or similar
// needs no explicit nudge); core draws it, in the SAME look `cellDimensions.ts`'s own dimension
// lines use (dashed, a canvas-sprite label), through a managed `THREE.Group` per registration.
//
// Coordinates are model space -- the SAME, unrecentred frame the builder's own cells use. The
// drawn group carries the scene's current recentring translation itself (`state/modelState.ts`'s
// `translation`, the same one `components/viewer/cellbuilder/sceneContext.ts`'s `syncOffset`
// applies to the cell container), kept in step by a subscription here: a plugin names a line's
// endpoints once, in the builder's own frame, and never has to know whether (or how far) the
// scene happens to be recentred right now, or repeat the work core's own loader/recentring
// already does for every other model in the scene.
//
// No picking: every line and label disables its own raycast (`Object3D.raycast = () => {}`,
// the same convention `cellbuilder/mirrorPreviewOverlay.ts` and friends use), so an annotation
// never stands in front of whatever a click is meant to reach.

import * as THREE from "three";
import {useModelState} from "@/state/modelState";
import {requestRender} from "@/state/perfStore";

/** One world-space line a plugin draws, optionally labelled. Coordinates are model space -- see
 *  `registerSceneAnnotations`. */
export interface SceneAnnotationLine {
    /** Unique within its spec's own `lines()` call; not read by core beyond that. */
    id: string;
    from: readonly [number, number, number];
    to: readonly [number, number, number];
    /** 0xRRGGBB; default a neutral grey (the same the builder's own move-measure ghost uses). */
    color?: number;
    /** Shown at `labelAt`, or the line's own midpoint when that is absent. */
    label?: string;
    labelAt?: readonly [number, number, number];
    /** Default true -- the look `cellDimensions.ts`'s own dimension lines use. */
    dashed?: boolean;
    /** Arrowheads (cones pointing out of the line's own ends, `cellDimensions.ts`'s own look) at
     *  `"start"`, `"end"`, `"both"`, or none (the default) -- a grid-spacing dimension wants
     *  both, a plain reference line none. */
    arrows?: "both" | "start" | "end" | "none";
}

/** A plugin's own set of annotation lines, redrawn by core (see `registerSceneAnnotations`). */
export interface SceneAnnotationSpec {
    /** Unique among every REGISTERED spec; a later registration under the same id replaces the
     *  earlier one (same convention as `registerColorBySource`). */
    id: string;
    /** Pulled fresh on every (re)draw: registration, `requestSceneAnnotationsRedraw(id)`, and
     *  `when()` turning true after being false. */
    lines(): readonly SceneAnnotationLine[];
    /** Drawn only while this holds (default: always); re-checked on every actual render frame
     *  (`THREE.Object3D.onBeforeRender`, so the on-demand render loop still has to actually draw
     *  a frame for the check to run -- the same frame a `when()` flip's own effect would need
     *  drawn anyway). */
    when?(): boolean;
}

interface Registration {
    spec: SceneAnnotationSpec;
    owner: string;
}

/** Every registered spec, by id. */
const registered = new Map<string, Registration>();

/** What is actually drawn for a registered id: its own sub-group of `root`, and the `when()`
 *  result its content was last built for. */
interface Drawn {
    group: THREE.Group;
    lastWhen: boolean;
}
const drawn = new Map<string, Drawn>();

/** The container every spec's own sub-group lives under, carrying the scene's translation; null
 *  until `mountSceneAnnotations` runs (nothing to draw into yet -- `registerSceneAnnotations`
 *  still records the registration, drawn once a viewport mounts). */
let root: THREE.Group | null = null;

const DEFAULT_COLOR = 0x9ca3af;
const DASH_SIZE = 0.15;
const GAP_SIZE = 0.08;
const LABEL_W = 256;
const LABEL_H = 64;
const LABEL_PLATE = "rgba(17,24,39,0.86)";
const LABEL_SCALE: readonly [number, number] = [0.12, 0.03];
const RENDER_ORDER = 7;

/** A length label sprite in the same look `cellDimensions.ts`'s own dimension labels use (a
 *  dark rounded plate, the line's own colour, bold monospace) -- duplicated rather than reached
 *  into, the same call `buildSceneScope.ts`'s `builderMaxX` makes for a few lines of its own: a
 *  cellbuilder-only module is not a seam a general scene feature should depend on. */
function labelSprite(text: string, color: number): THREE.Sprite {
    const canvas = document.createElement("canvas");
    canvas.width = LABEL_W;
    canvas.height = LABEL_H;
    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    const g = canvas.getContext("2d");
    if (g) {
        g.fillStyle = LABEL_PLATE;
        const r = 12;
        g.beginPath();
        g.moveTo(r, 2);
        g.arcTo(LABEL_W - 2, 2, LABEL_W - 2, LABEL_H - 2, r);
        g.arcTo(LABEL_W - 2, LABEL_H - 2, 2, LABEL_H - 2, r);
        g.arcTo(2, LABEL_H - 2, 2, 2, r);
        g.arcTo(2, 2, LABEL_W - 2, 2, r);
        g.fill();
        g.fillStyle = `#${color.toString(16).padStart(6, "0")}`;
        g.font = "bold 34px ui-monospace, monospace";
        g.textAlign = "center";
        g.textBaseline = "middle";
        g.fillText(text, LABEL_W / 2, LABEL_H / 2 + 2);
        tex.needsUpdate = true;
    }
    const sprite = new THREE.Sprite(
        new THREE.SpriteMaterial({map: tex, depthTest: false, transparent: true, sizeAttenuation: false, toneMapped: false}),
    );
    sprite.scale.set(LABEL_SCALE[0], LABEL_SCALE[1], 1);
    sprite.renderOrder = RENDER_ORDER + 1;
    return sprite;
}

function midpoint(a: readonly [number, number, number], b: readonly [number, number, number]): [number, number, number] {
    return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2];
}

const ARROW_HEAD_MIN = 0.08;
const ARROW_HEAD_MAX = 0.25;
const ARROW_UP = new THREE.Vector3(0, 1, 0);

/** One arrowhead cone (`cellDimensions.ts`'s own look) at `tip`, pointing along `dir` (unit). */
function arrowHead(tip: THREE.Vector3, dir: THREE.Vector3, color: number, headLen: number): THREE.Mesh {
    const cone = new THREE.Mesh(
        new THREE.ConeGeometry(headLen * 0.35, headLen, 12),
        new THREE.MeshBasicMaterial({color, depthTest: false, transparent: true}),
    );
    cone.position.copy(tip).addScaledVector(dir, -headLen / 2);
    cone.quaternion.setFromUnitVectors(ARROW_UP, dir);
    cone.renderOrder = RENDER_ORDER;
    cone.userData.__excludeFromFit = true;
    cone.raycast = () => {};
    return cone;
}

/** One drawn line (and its label and arrowheads, if it has them), never picked and never
 *  counted into a fit. */
function buildLine(ln: SceneAnnotationLine): THREE.Object3D[] {
    const color = ln.color ?? DEFAULT_COLOR;
    const dashed = ln.dashed ?? true;
    const from = new THREE.Vector3(...ln.from);
    const to = new THREE.Vector3(...ln.to);
    const geom = new THREE.BufferGeometry().setFromPoints([from, to]);
    const material = dashed
        ? new THREE.LineDashedMaterial({color, dashSize: DASH_SIZE, gapSize: GAP_SIZE, depthTest: false, transparent: true})
        : new THREE.LineBasicMaterial({color, depthTest: false, transparent: true});
    const line = new THREE.Line(geom, material);
    line.frustumCulled = false;
    line.renderOrder = RENDER_ORDER;
    line.userData.__excludeFromFit = true;
    line.raycast = () => {};
    if (dashed) line.computeLineDistances();
    const out: THREE.Object3D[] = [line];
    const arrows = ln.arrows ?? "none";
    if (arrows !== "none") {
        const length = from.distanceTo(to);
        if (length > 1e-6) {
            const dir = to.clone().sub(from).normalize();
            const headLen = Math.min(Math.max(ARROW_HEAD_MIN, length / 8), ARROW_HEAD_MAX, length * 0.4);
            if (arrows === "end" || arrows === "both") out.push(arrowHead(to, dir, color, headLen));
            if (arrows === "start" || arrows === "both") out.push(arrowHead(from, dir.clone().negate(), color, headLen));
        }
    }
    if (ln.label) {
        const at = ln.labelAt ?? midpoint(ln.from, ln.to);
        const sprite = labelSprite(ln.label, color);
        sprite.position.set(at[0], at[1], at[2]);
        sprite.userData.__excludeFromFit = true;
        sprite.raycast = () => {};
        out.push(sprite);
    }
    return out;
}

/** Remove and free everything drawn in `group` (not the group itself: it is reused across
 *  redraws, only disposed -- with its parent -- on unregister). */
function clearGroup(group: THREE.Group): void {
    for (let i = group.children.length - 1; i >= 0; i--) {
        const o = group.children[i];
        if (o instanceof THREE.Sprite) {
            o.material.map?.dispose();
            o.material.dispose();
        } else if (o instanceof THREE.Line || o instanceof THREE.Mesh) {
            o.geometry.dispose();
            (o.material as THREE.Material).dispose();
        }
        group.remove(o);
    }
}

/** Rebuild (or remove) what is drawn for `id`: the one place a redraw happens, called by
 *  registration, `requestSceneAnnotationsRedraw`, and the per-frame `when()` check below. A
 *  no-op before `mountSceneAnnotations` runs (`root` null) -- nothing to draw into yet; the
 *  mount itself redraws every already-registered id. */
function redraw(id: string): void {
    if (!root) return;
    const reg = registered.get(id);
    const existing = drawn.get(id);
    if (!reg) {
        if (existing) {
            clearGroup(existing.group);
            root.remove(existing.group);
            drawn.delete(id);
            requestRender();
        }
        return;
    }
    const visible = reg.spec.when ? reg.spec.when() : true;
    const d = existing ?? {group: new THREE.Group(), lastWhen: visible};
    if (!existing) {
        d.group.name = `__scene_annotation__${id}`;
        d.group.userData.__excludeFromFit = true;
        root.add(d.group);
        drawn.set(id, d);
    }
    clearGroup(d.group);
    if (visible) for (const ln of reg.spec.lines()) for (const o of buildLine(ln)) d.group.add(o);
    d.group.visible = visible;
    d.lastWhen = visible;
    requestRender();
}

/** Re-check every registered spec's `when()`; redraws only the ones that flipped (or have never
 *  been drawn at all). Called once per actual render frame while anything is registered -- see
 *  `mountSceneAnnotations`'s ticker. */
function checkWhenFlips(): void {
    for (const [id, reg] of registered) {
        const visible = reg.spec.when ? reg.spec.when() : true;
        const d = drawn.get(id);
        if (!d || d.lastWhen !== visible) redraw(id);
    }
}

/** Register a plugin's own world-space annotation lines (`owner`: an id/name for diagnostics,
 *  the same role it plays for `registerColorBySource`). Draws (or schedules, if no viewport has
 *  mounted yet) at once; the returned function unregisters -- disposing everything drawn for
 *  this id -- and is a no-op once called, or once a later registration under the same `spec.id`
 *  has replaced this one (the same guard `plugins/sceneLayers.ts`'s `own` uses, so an unregister
 *  that runs late can never remove something it no longer owns). */
export function registerSceneAnnotations(spec: SceneAnnotationSpec, owner: string): () => void {
    const entry: Registration = {spec, owner};
    registered.set(spec.id, entry);
    redraw(spec.id);
    let active = true;
    return () => {
        if (!active) return;
        active = false;
        if (registered.get(spec.id) !== entry) return;
        registered.delete(spec.id);
        redraw(spec.id);
    };
}

/** Ask core to pull `lines()` again and redraw: the plugin's own `lines()` moved and `when()`
 *  alone would not have noticed (its value did not change). A no-op for an id nothing has
 *  registered, or before a viewport has mounted (nothing to draw into yet). */
export function requestSceneAnnotationsRedraw(id: string): void {
    redraw(id);
}

/** Add the annotations container to `scene` and start its render-frame `when()` poll; returns
 *  the matching teardown. One call per mounted three.js viewport (`SceneAnnotationsController`,
 *  `CanvasWrapper.tsx` -- the SAME viewport `cellDimensions.ts` itself draws into). */
export function mountSceneAnnotations(scene: THREE.Scene): () => void {
    root = new THREE.Group();
    root.name = "__scene_annotations__";
    root.userData.__excludeFromFit = true;
    const t = useModelState.getState().translation;
    root.position.set(t?.x ?? 0, t?.y ?? 0, t?.z ?? 0);
    scene.add(root);

    const unsubTranslation = useModelState.subscribe((s, prev) => {
        if (s.translation === prev.translation || !root) return;
        root.position.set(s.translation?.x ?? 0, s.translation?.y ?? 0, s.translation?.z ?? 0);
        requestRender();
    });

    // A degenerate, always-visible point: `onBeforeRender` is this module's one hook into the
    // render loop (plain `THREE.Object3D`/`Group` never gets it -- only a drawn leaf does), used
    // solely to re-check every registered spec's `when()` each actual frame. It cannot live
    // under `root` or inside a spec's own (possibly hidden) group: either could be invisible
    // exactly when a flip needs noticing.
    const ticker = new THREE.Points(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3()]),
        new THREE.PointsMaterial({size: 0, transparent: true, opacity: 0, depthTest: false}),
    );
    ticker.name = "__scene_annotations_ticker__";
    ticker.frustumCulled = false;
    ticker.raycast = () => {};
    ticker.onBeforeRender = checkWhenFlips;
    scene.add(ticker);

    for (const id of registered.keys()) redraw(id);

    return () => {
        for (const id of [...drawn.keys()]) {
            const d = drawn.get(id);
            if (!d) continue;
            clearGroup(d.group);
            root?.remove(d.group);
        }
        drawn.clear();
        unsubTranslation();
        ticker.geometry.dispose();
        (ticker.material as THREE.Material).dispose();
        scene.remove(ticker);
        if (root) scene.remove(root);
        root = null;
    };
}

/** Test-only: every registered id, in registration order. */
export function registeredSceneAnnotationIds(): string[] {
    return [...registered.keys()];
}
