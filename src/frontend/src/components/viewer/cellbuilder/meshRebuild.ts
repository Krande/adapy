/**
 * Cell MESH RECONCILIATION.
 *
 * Owns: rebuilding the editable cell meshes from the store (boxes for cells,
 * equipment and openings; swept band proxies for loft bays), drawing the
 * read-only companion models, and applying per-cell hide. Rebuilt wholesale on
 * change — the geometry is boxes and an incremental diff would buy complexity
 * against a cost nobody can measure.
 */

import * as THREE from "three";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useCompanionModelStore} from "@/state/companionModelStore";
import {useKindVisibilityStore} from "@/state/kindVisibilityStore";
import {requestRender} from "@/state/perfStore";
import {bandFaceIds} from "@/utils/cellbuilder/loft";
import {cellKindKey, isKindVisible} from "@/utils/cellbuilder/kindVisibility";
import {includeLook, itemIncludeState} from "@/utils/cellbuilder/include";
import {useIncludeViewStore} from "@/state/includeViewStore";
import {BOX_FACE_SIDES} from "@/utils/cellbuilder/snap";
import {DEPTH_REACH_KEY} from "@/viewport/sceneMirror";
import {BASE_OPACITY, CELL_DEPTH_REACH, EXCLUDED_DASH, EXCLUDED_GAP, LOFT_COLOR, LOFT_OPACITY, colorForKind} from "./sceneConstants";
import type {CellBuilderScene} from "./sceneContext";
import {ringsEdgesGeometry, sweptBandGeometry, sweptBandGroupedGeometry} from "./geometryHelpers";
import {baseColourFor, disposeMesh, refreshFaceStyles} from "./overlays";
import {displayBoxForCell} from "./cadPreview";
import {boxStructure, structureFrame} from "./structureFrames";
import {clipWithModel} from "@/utils/scene/section_clipping";

/** Draw every companion showing topology as plain, non-interactive boxes.
 *
 * Rebuilt wholesale on change: a companion set is a handful of models, the
 * geometry is boxes, and an incremental diff here would be complexity
 * bought against a cost nobody can measure. */
export const rebuildCompanions = (ctx: CellBuilderScene) => {
    for (let i = ctx.companionsGroup.children.length - 1; i >= 0; i--) {
        const o = ctx.companionsGroup.children[i];
        o.traverse((m: any) => {
            if (m.isMesh || m.isLineSegments) disposeMesh(ctx, m);
        });
        ctx.companionsGroup.remove(o);
    }

    const {companions} = useCompanionModelStore.getState();
    for (const c of Object.values(companions)) {
        if (c.rep !== "topology") continue;
        // One group per model so its offset is a single transform rather
        // than baked into every box — moving it is then a position write.
        const modelGroup = new THREE.Group();
        modelGroup.name = `__companion__${c.modelId}`;
        modelGroup.position.x = c.offsetX;
        for (const cell of c.cells) {
            const geo = new THREE.BoxGeometry(cell.size[0], cell.size[1], cell.size[2]);
            const mesh = new THREE.Mesh(
                geo,
                new THREE.MeshBasicMaterial({
                    color: colorForKind(cell.kind),
                    transparent: true,
                    // Dimmer than the edited model: at a glance, which one
                    // you are editing must be unambiguous.
                    opacity: BASE_OPACITY * 0.45,
                    depthWrite: false,
                }),
            );
            mesh.position.set(
                cell.origin[0] + cell.size[0] / 2,
                cell.origin[1] + cell.size[1] / 2,
                cell.origin[2] + cell.size[2] / 2,
            );
            // Not pickable, not fittable: a companion is scenery.
            mesh.raycast = () => {};
            mesh.userData.__excludeFromFit = true;
            modelGroup.add(mesh);
        }
        ctx.companionsGroup.add(modelGroup);
    }
    clipWithModel(ctx.companionsGroup);
    requestRender();
};

export const rebuild = (ctx: CellBuilderScene) => {
    for (let i = ctx.cellsGroup.children.length - 1; i >= 0; i--) {
        const o = ctx.cellsGroup.children[i];
        o.traverse((m: any) => {
            if (m.isMesh || m.isLineSegments) disposeMesh(ctx, m);
        });
        ctx.cellsGroup.remove(o);
    }
    ctx.meshById.clear();
    ctx.hovered = null;
    ctx.hoveredEdge = null;

    const st = useCellBuilderStore.getState();
    // What the build leaves out (INCLUDE false, or its structure's) is drawn as the include view
    // says: faint with dashed edges, hidden, or like the rest (state/includeViewStore).
    const view = useIncludeViewStore.getState().view;
    if (st.active) {
        const allCells = Object.values(st.cells);
        for (const cell of allCells) {
            const look = includeLook(itemIncludeState(cell, st.cells, st.groups, st.loftMembers), view);
            // Drawn at its stored (structure-relative) box, in its structure's frame (./structureFrames.ts).
            const frame = structureFrame(ctx.cellsGroup, boxStructure(st, {cell}), st.groups);
            // Loft band: a read-only swept proxy drawn from its two profile
            // rings, with the two station rings as the edge overlay. Same
            // meshById/__cellId plumbing as a box, so click-select + hide +
            // the whole-cell highlight all work identically — only the
            // geometry source differs (band instead of BoxGeometry).
            if (cell.kind === "loft" && cell.loft) {
                const [lo, hi] = cell.loft.rings;
                // Per-face pickable when the two rings match (homogeneous
                // rectangle/circle band): one material per side panel + the
                // two caps, so a face pick resolves to a loft face id. A
                // mismatched-count band degrades to a single translucent
                // material (whole-band pick only). DoubleSide so winding is moot.
                const grouped = sweptBandGroupedGeometry(lo, hi);
                const loftMat = () =>
                    new THREE.MeshBasicMaterial({
                        color: LOFT_COLOR,
                        transparent: true,
                        opacity: LOFT_OPACITY,
                        depthWrite: false,
                        side: THREE.DoubleSide,
                    });
                let mesh: THREE.Mesh;
                if (grouped) {
                    const {edges, caps} = bandFaceIds(cell.loft);
                    const faceIds = [...edges, caps[0], caps[1]];
                    mesh = new THREE.Mesh(
                        grouped,
                        faceIds.map(() => loftMat()),
                    );
                    // Member-relative loft face id per material index (drives
                    // per-face selection highlight + excluded-panel dimming).
                    mesh.userData.__loftFaceIds = faceIds;
                } else {
                    mesh = new THREE.Mesh(sweptBandGeometry(lo, hi), loftMat());
                }
                mesh.userData.__cellId = cell.id;
                mesh.userData.__includeLook = look;
                mesh.userData[DEPTH_REACH_KEY] = CELL_DEPTH_REACH;
                const ringEdges = edgeLines(ringsEdgesGeometry(lo, hi), LOFT_COLOR, look.dimmed);
                mesh.add(ringEdges);
                frame.add(mesh);
                ctx.meshById.set(cell.id, mesh);
                continue;
            }
            // A CAD-backed equipment fits its editable box to the loaded CAD
            // mesh's bounds (so the box wraps the real geometry, not the
            // declared LX/LY/LZ); everything else uses its declared box.
            const {box: dbox, cadFitted} = displayBoxForCell(ctx, cell);
            const geo = new THREE.BoxGeometry(...dbox.size);
            // A space draws in its structure's blueprint colour (or the group tint); see overlays.ts.
            const color = baseColourFor(cell, allCells, st.groups);
            // One material per BoxGeometry group (+X,-X,+Y,-Y,+Z,-Z) so a
            // single face can highlight on hover/selection. DoubleSide (as the loft bands above
            // already are): with a side excluded (its material set invisible,
            // overlays.ts), the default FrontSide culled the OTHER faces' back faces, so looking
            // in through the hole showed nothing. pickBuilderMesh already raycasts with the
            // material's own side and skips invisible materials, so a click through the removed
            // side hits the inner far face, as intended.
            const mats = BOX_FACE_SIDES.map(
                () =>
                    new THREE.MeshBasicMaterial({
                        color,
                        transparent: true,
                        opacity: BASE_OPACITY,
                        depthWrite: false,
                        side: THREE.DoubleSide,
                    }),
            );
            const mesh = new THREE.Mesh(geo, mats);
            // Superimposed on the compiled model, whose plates lie a little outside the box: the box still shows.
            mesh.userData[DEPTH_REACH_KEY] = CELL_DEPTH_REACH;
            mesh.position.set(
                dbox.origin[0] + dbox.size[0] / 2,
                dbox.origin[1] + dbox.size[1] / 2,
                dbox.origin[2] + dbox.size[2] / 2,
            );
            // Equipment can carry a rotation (gizmo / manual panel). Spin the
            // box preview about the footprint centre so it matches the
            // compiled body; the box-centre orbits that pivot. A CAD-fitted
            // box already wraps the placed (rotated) geometry — its AABB has
            // the rotation baked in — so it stays axis-aligned here.
            const rot = cell.rotation;
            if (!cadFitted && cell.kind === "equipment" && rot && (rot[0] || rot[1] || rot[2])) {
                const euler = new THREE.Euler(
                    THREE.MathUtils.degToRad(rot[0]),
                    THREE.MathUtils.degToRad(rot[1]),
                    THREE.MathUtils.degToRad(rot[2]),
                    "ZYX",
                );
                mesh.quaternion.setFromEuler(euler);
                const pivot = new THREE.Vector3(
                    cell.origin[0] + cell.size[0] / 2,
                    cell.origin[1] + cell.size[1] / 2,
                    cell.origin[2],
                );
                const offset = new THREE.Vector3(0, 0, cell.size[2] / 2).applyEuler(euler);
                mesh.position.copy(pivot).add(offset);
            }
            mesh.userData.__cellId = cell.id;
            mesh.userData.__includeLook = look;
            const edges = edgeLines(new THREE.EdgesGeometry(geo), color, look.dimmed);
            mesh.add(edges);
            frame.add(mesh);
            ctx.meshById.set(cell.id, mesh);
        }
    }
    ctx.cellsGroup.visible = st.cellsVisible;
    applyCellVisibility(ctx);
    ctx.ghost.visible = false;
    ctx.ghostBox = null;
    refreshFaceStyles(ctx);
    // Section planes: materials are re-created above on every rebuild, so they must be
    // re-tagged and re-clipped every time too, not just when a plane is added/moved. `refreshFaceStyles`
    // only mutates colour/opacity on these same material instances, so it needs no clipping of its own.
    clipWithModel(ctx.cellsGroup);
};

/** A box's or a loft band's edges: solid, or dashed for a component the build leaves out. */
const edgeLines = (geometry: THREE.BufferGeometry, color: number, dashed: boolean): THREE.LineSegments => {
    const lines = new THREE.LineSegments(
        geometry,
        dashed
            ? new THREE.LineDashedMaterial({color, dashSize: EXCLUDED_DASH, gapSize: EXCLUDED_GAP, transparent: true, opacity: 0.7})
            : new THREE.LineBasicMaterial({color}),
    );
    if (dashed) lines.computeLineDistances();
    return lines;
};

// Per-cell hide (the "Hide selected" analogue): a hidden cell's box is made
// invisible; pickBuilderMesh also drops it so it stops absorbing clicks. So is a
// component the include view hides ("Included only"), and so is a cell whose own
// kind toggle (Spaces/Equipment/Openings, Topology Input's "Show" toggles) is off --
// independent of the hidden set, never changed by Hide/Unhide all (kindVisibility.ts's
// header note has the full rule).
export const applyCellVisibility = (ctx: CellBuilderScene) => {
    const st = useCellBuilderStore.getState();
    const hidden = st.hiddenCellIds;
    const kv = useKindVisibilityStore.getState().kindVisibility;
    for (const [cellId, mesh] of ctx.meshById) {
        // A cell shown as CAD hides its placeholder box (the CAD stands in).
        const shown = (mesh.userData.__includeLook as {visible: boolean} | undefined)?.visible ?? true;
        const cell = st.cells[cellId];
        const kindShown = !cell || isKindVisible(kv, cellKindKey(cell));
        mesh.visible = shown && kindShown && !hidden.includes(cellId) && !ctx.cadPreviewShown.has(cellId);
    }
};

// ── "Show as CAD" per-object previews ─────────────────────────────
