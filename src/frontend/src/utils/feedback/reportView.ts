// How the view looks, for a feedback item, and putting it back: the camera, the section planes and the
// display settings. Checked and bounded by the server (`ada.comms.rest.report_model.validate_view`).
//
// The camera and the planes are in the models' own coordinates. A viewport moves what it loads near
// the origin (state/sceneFrameStore: world = model + offset), and that offset can be another one when
// the same model is opened again.

import {APPEARANCE_DEFAULTS, sanitizeAppearance, useAppearanceStore, type AppearanceSettings} from "@/state/appearanceStore";
import {holdKept} from "@/state/browserStorage";
import {KEPT_OPTIONS, keptOptions, useOptionsStore, type OptionsState} from "@/state/optionsStore";
import {useProjectionStore} from "@/state/projectionStore";
import {setLookBorrowed} from "@/state/reportedView";
import {sceneOffset, type SceneOffset} from "@/state/sceneFrameStore";
import {useSectionStore, type SectionPlane, type SectionState} from "@/state/sectionStore";

type Vec3 = [number, number, number];
type Options = Partial<Pick<OptionsState, (typeof KEPT_OPTIONS)[number]>> & {orthographic?: boolean};
type Appearance = Partial<Omit<AppearanceSettings, "presetRestore">>;

/** As many as the server takes. */
const PLANES_MAX = 32;

export interface ReportPlane {
    label: string;
    normal: Vec3;
    /** normal . x + constant = 0 in the models' own coordinates. */
    constant: number;
    enabled: boolean;
}

export interface ReportView {
    v: 1;
    /** Minus `translation`, the offset the models were drawn by. */
    camera?: {position: Vec3; target: Vec3; up: Vec3; translation: Vec3 | null};
    planes: ReportPlane[];
    caps?: {visible: boolean; own_color: boolean; color: string};
    options?: Options;
    appearance?: Appearance;
}

const along = (n: readonly number[], o: SceneOffset | null) => (o ? n[0] * o[0] + n[1] * o[1] + n[2] * o[2] : 0);

/** Planes as the store has them (world) in the models' own coordinates. */
export function planesToModel(planes: readonly SectionPlane[], offset: SceneOffset | null): ReportPlane[] {
    return planes.map(({label, normal, constant, enabled}) => ({label, normal: [...normal] as Vec3, constant: constant + along(normal, offset), enabled}));
}

/** The other way, for the offset the models are drawn by now. */
export function planesToScene(planes: readonly ReportPlane[], offset: SceneOffset | null): SectionPlane[] {
    return planes.map((p, i) => ({...p, id: `reported_${i + 1}`, constant: p.constant - along(p.normal, offset)}));
}

function displayNow(): {options: Options; appearance: Appearance} {
    const o = useOptionsStore.getState();
    const {presetRestore: _own, ...appearance} = sanitizeAppearance(useAppearanceStore.getState());
    return {
        options: {...Object.fromEntries(KEPT_OPTIONS.map((k) => [k, o[k]])), orthographic: useProjectionStore.getState().orthographic},
        appearance,
    };
}

/** How the view looks now. */
export async function captureReportView(): Promise<ReportView> {
    const {captureLoadingView} = await import("@/utils/scene/loadingView");
    const camera = captureLoadingView();
    const s = useSectionStore.getState();
    return {
        v: 1,
        ...(camera ? {camera: {position: camera.position, target: camera.target, up: camera.up, translation: camera.translation}} : {}),
        planes: planesToModel(s.planes.slice(0, PLANES_MAX), sceneOffset()),
        caps: {visible: s.capsVisible, own_color: s.capUseGeometryColor, color: s.capColor},
        ...displayNow(),
    };
}

const isVec3 = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every((n) => Number.isFinite(n));

/** The view of a stored report, or null when it has none this version can show. */
export function readReportView(raw: unknown): ReportView | null {
    const v = raw as Partial<ReportView> | null | undefined;
    if (!v || v.v !== 1 || !Array.isArray(v.planes)) return null;
    const c = v.camera;
    const camera = c && isVec3(c.position) && isVec3(c.target) && isVec3(c.up) ? {...c, translation: isVec3(c.translation) ? c.translation : null} : undefined;
    const planes = v.planes.filter((p) => p && isVec3(p.normal) && Number.isFinite(p.constant));
    return {...(v as ReportView), camera, planes};
}

/** Put the section planes of `view` where they were in the models, now that these are in the scene. */
export function applyReportPlanes(view: ReportView): void {
    const planes = planesToScene(view.planes, sceneOffset());
    useSectionStore.setState({
        planes,
        activeId: [...planes].reverse().find((p) => p.enabled)?.id ?? null,
    });
}

/** Take every section plane away: they cut the scene that is closed. */
export function dropPlanes(): void {
    useSectionStore.setState({planes: [], activeId: null});
}

/** How many section planes there are, for the form and the admin's page. */
export function planesInWords(planes: readonly {enabled: boolean}[]): string {
    if (!planes.length) return "none";
    const off = planes.filter((p) => !p.enabled).length;
    return `${planes.length}${off ? ` (${off} switched off)` : ""}`;
}

// ── The reporter's display settings, on this page only ───────────────────────────────────────────

const STORED_UNDER = [useOptionsStore, useAppearanceStore, useProjectionStore].map((s) => s.persist.getOptions().name!);

/** The user's own settings while the reporter's are shown. */
let own: {options: Partial<OptionsState>; appearance: AppearanceSettings; orthographic: boolean; caps: Pick<SectionState, "capsVisible" | "capUseGeometryColor" | "capColor">; release: () => void} | null = null;

/** Show the display settings of `view`. What the browser keeps of the user's own stays as it is, so a
 *  reload brings them back, and so does `backToOwnLook`; until then nothing else is kept. */
export function borrowLook(view: Pick<ReportView, "options" | "appearance" | "caps">): void {
    const o = useOptionsStore.getState();
    const a = useAppearanceStore.getState();
    const {capsVisible, capUseGeometryColor, capColor} = useSectionStore.getState();
    own ??= {
        options: Object.fromEntries(KEPT_OPTIONS.map((k) => [k, o[k]])),
        appearance: Object.fromEntries(Object.keys(APPEARANCE_DEFAULTS).map((k) => [k, a[k as keyof AppearanceSettings]])) as unknown as AppearanceSettings,
        orthographic: useProjectionStore.getState().orthographic,
        caps: {capsVisible, capUseGeometryColor, capColor},
        release: holdKept(STORED_UNDER),
    };
    setLookBorrowed(isLookBorrowed());
    if (view.options) useOptionsStore.setState(keptOptions(view.options));
    if (typeof view.options?.orthographic === "boolean") useProjectionStore.setState({orthographic: view.options.orthographic});
    if (view.appearance) useAppearanceStore.setState(sanitizeAppearance({...own.appearance, ...view.appearance, presetRestore: null}));
    if (view.caps) useSectionStore.setState({capsVisible: view.caps.visible, capUseGeometryColor: view.caps.own_color, capColor: view.caps.color});
}

export const isLookBorrowed = () => own !== null;

export function backToOwnLook(): void {
    if (!own) return;
    useOptionsStore.setState(own.options);
    useAppearanceStore.setState(own.appearance);
    useProjectionStore.setState({orthographic: own.orthographic});
    useSectionStore.setState(own.caps);
    own.release();
    own = null;
    setLookBorrowed(isLookBorrowed());
}
