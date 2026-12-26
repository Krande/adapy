import {create} from "zustand";
import {persist} from "zustand/middleware";

// Gallery mode: a small prev/next HUD. The "files" walk cycles the
// current scope's loadable FILES one at a time (clear → load). The
// "geoms" walk cycles the GEOMS already in the scene, selecting +
// framing each in turn (a slideshow of the model's parts), in one of
// three orders:
//   - "scene": scene/batched-mesh traversal order (roughly load order).
//   - "density": triangles per surface area — heaviest/most-detailed
//     geometry first.
//   - "tree": the model tree's hierarchy order (parent → children DFS).
//   - "distorted": only geoms with a "crows-nest" spike (a thin triangle
//     shooting out past the geometry), worst-first — the tessellation-bug
//     inspector. Forces geometry edges on so the spikes are visible.
// "hideUnselected" optionally isolates the current geom during a geom
// walk (hides everything else) so it reads clearly.
//
// The walk preferences persist; gallery mode itself does not -- every page load starts with it
// off. The per-walk index is transient and lives in GalleryControls.
export type GalleryWalk = "files" | "geoms";
export type GeomWalkOrder = "scene" | "density" | "tree" | "distorted";

interface GalleryState {
    enabled: boolean;
    setEnabled: (v: boolean) => void;
    toggle: () => void;

    walk: GalleryWalk;
    setWalk: (w: GalleryWalk) => void;

    geomOrder: GeomWalkOrder;
    setGeomOrder: (o: GeomWalkOrder) => void;

    hideUnselected: boolean;
    setHideUnselected: (v: boolean) => void;
    toggleHideUnselected: () => void;

    // Measured height (px) of the mobile gallery bar so bottom-anchored overlays (the audit toast)
    // can stack ABOVE it instead of overlapping. 0 when the bar isn't shown (desktop / gallery off).
    // Transient — not persisted.
    mobileBarHeight: number;
    setMobileBarHeight: (h: number) => void;

    // A folder the FILES walk is narrowed to (`scope` = the scope it was opened for; the filter only
    // applies while that scope is current). Set by "Walk this folder" on a folder or an export run;
    // null = the whole scope, the gallery's own behaviour. Transient -- not persisted: a filter
    // silently surviving a reload would read as files gone missing.
    folderFilter: {scope: string; folder: string} | null;
    setFolderFilter: (f: {scope: string; folder: string} | null) => void;

    /** The desktop panel's width (px), and the thumbnail grid's height (px) when expanded. */
    panelWidth: number;
    gridHeight: number;
    setPanelSize: (size: {width?: number; gridHeight?: number}) => void;
    /** Thumbnails over several rows instead of one. */
    expanded: boolean;
    toggleExpanded: () => void;
}

export const GALLERY_PANEL_MIN_WIDTH = 360;
export const GALLERY_GRID_MIN_HEIGHT = 120;

export const useGalleryStore = create<GalleryState>()(
    persist(
        (set) => ({
            enabled: false,
            setEnabled: (v) => set({enabled: v}),
            toggle: () => set((s) => ({enabled: !s.enabled})),

            walk: "files",
            setWalk: (walk) => set({walk}),

            geomOrder: "scene",
            setGeomOrder: (geomOrder) => set({geomOrder}),

            hideUnselected: false,
            setHideUnselected: (hideUnselected) => set({hideUnselected}),
            toggleHideUnselected: () => set((s) => ({hideUnselected: !s.hideUnselected})),

            mobileBarHeight: 0,
            setMobileBarHeight: (mobileBarHeight) => set({mobileBarHeight}),

            folderFilter: null,
            setFolderFilter: (folderFilter) => set({folderFilter}),

            panelWidth: 560,
            gridHeight: 260,
            setPanelSize: ({width, gridHeight}) =>
                set((s) => ({
                    panelWidth: width === undefined ? s.panelWidth : Math.max(GALLERY_PANEL_MIN_WIDTH, Math.round(width)),
                    gridHeight:
                        gridHeight === undefined ? s.gridHeight : Math.max(GALLERY_GRID_MIN_HEIGHT, Math.round(gridHeight)),
                })),
            expanded: false,
            toggleExpanded: () => set((s) => ({expanded: !s.expanded})),
        }),
        {
            name: "ada-gallery",
            partialize: (s) => ({
                walk: s.walk,
                geomOrder: s.geomOrder,
                hideUnselected: s.hideUnselected,
                panelWidth: s.panelWidth,
                gridHeight: s.gridHeight,
                expanded: s.expanded,
            }),
            // Gallery mode is opt-in per page load, including over an `enabled` stored by older builds.
            merge: (persisted, current) => ({...current, ...(persisted as Partial<GalleryState>), enabled: false}),
        },
    ),
);
