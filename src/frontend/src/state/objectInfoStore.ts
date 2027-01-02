import {create} from 'zustand';

/** What the last click found. */
interface PickedObject {
    name: string | null;
    // Which selection-tree node the name came from. A display name is not an
    // identity — names repeat thousands of times in a real model, and a
    // container and one of its children can share one. The node id is unique,
    // so this is what lets a consumer look the selection back up in the tree
    // (ancestry, children, whether it carries geometry at all) instead of
    // re-deriving it from a string. null when the selection did not come from
    // the tree, or when nothing is selected.
    selectedNodeId: string | null;
    faceIndex: number | null;
    clickCoordinate: { x: number; y: number, z: number } | null;
    // Source face region of the last click (opt-in face-level picking): STEP/IFC entity id + the
    // 0-based face index within the solid. null when face picking is off or unavailable.
    clickedFace: { faceId: number; seq: number } | null;
    jsonData: any | null;
    // Source file owning the currently-selected object. Passed back
    // with MESH_INFO_REQUEST so the backend's per-file metadata index
    // can be scoped without ambiguity when multiple files are overlaid.
    fileName: string | null;
}

/** Every field of it: one added above has to be given here. */
const NOTHING_PICKED: PickedObject = {
    name: null,
    selectedNodeId: null,
    faceIndex: null,
    clickCoordinate: null,
    clickedFace: null,
    jsonData: null,
    fileName: null,
};

type ObjectInfoState = PickedObject & {
    setName: (name: string | null) => void;
    setSelectedNodeId: (selectedNodeId: string | null) => void;
    setFaceIndex: (faceIndex: number | null) => void;
    setClickCoordinate: (clickCoordinate: { x: number; y: number, z: number } | null) => void;
    setClickedFace: (clickedFace: { faceId: number; seq: number } | null) => void;
    setJsonData: (jsonData: any | null) => void;
    setFileName: (fileName: string | null) => void;
    /** Nothing is picked any more: every field above is emptied. */
    forgetPick: () => void;
    /** @deprecated The object info panel's flag. Ask `isPanelOpen("core:object-info")` (`@/viewer-core`); open and close it with `reveal` / `hide`. */
    show_info_box: boolean;
    /** @deprecated Use `toggle("core:object-info")` (or `reveal` / `hide`) from `@/viewer-core`, which the layout controls. */
    toggle: () => void;
};

export const useObjectInfoStore = create<ObjectInfoState>((set) => ({
    ...NOTHING_PICKED,
    forgetPick: () => set(NOTHING_PICKED),
    setName: (name) => set(() => ({name})),
    setSelectedNodeId: (selectedNodeId) => set(() => ({selectedNodeId})),
    setFaceIndex: (faceIndex) => set(() => ({faceIndex})),
    setClickCoordinate: (clickCoordinate) => set(() => ({clickCoordinate})),
    setClickedFace: (clickedFace) => set(() => ({clickedFace})),
    setJsonData: (jsonData) => set(() => ({jsonData})),
    setFileName: (fileName) => set(() => ({fileName})),
    show_info_box: false,
    toggle: () => set((state) => ({show_info_box: !state.show_info_box})),
}));
