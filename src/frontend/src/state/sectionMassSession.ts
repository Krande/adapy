// What the weight on each side of the active section plane is worked out by, for as long as it is on
// (`./sectionMassStore`, which loads this when it is switched on). The maths is `@/utils/scene/massSweep`, over
// the parts, the selection and the ticks of the mass overview (`@/state/massStore`).
//
// Changes are answered once a frame at most: a plane that only moved asks the sweep it has; a turned one, or
// another selection, puts the parts in order anew; a model that came or went has everything read again.

import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useLineageStore} from "@/state/lineageStore";
import {massEntriesNow, massIncludedNow, massScopeNow, useMassOverlayStore} from "@/state/massStore";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {massPlane, useSectionMassStore, type SectionMassResult} from "@/state/sectionMassStore";
import {useSectionDragStore, useSectionStore} from "@/state/sectionStore";
import {drawnMass, type DrawnMass, type MassSource} from "@/utils/scene/drawnMass";
import {upperDirection} from "@/utils/scene/massSplit";
import {MassSweep, type CutWay} from "@/utils/scene/massSweep";
import {massParts, takeoffOf, emptyAccumulators, type MassCategoryKey, type MassPart, type MassTakeoffInput, type MassTakeoffResult, type Vec3} from "@/utils/scene/massTakeoff";
import {showSectionMassMarkers} from "@/utils/scene/sectionMassMarkers";
import {sectionBounds, subscribeSectionBounds} from "@/viewport/api/sectionBounds";
import {activeViewport, subscribeSelection} from "@/viewport/api/viewportApi";

/** What has to be looked at again, the least first. */
type Work = "plane" | "scope" | "model";
const ORDER: readonly Work[] = ["plane", "scope", "model"];

interface Scoped {
    parts: MassPart[];
    names: ReadonlySet<string> | null;
    withoutMass: number;
    sweep: MassSweep | null;
    /** The overview for the ticks it was added up with. */
    overview: MassTakeoffResult | null;
    included: MassTakeoffInput["included"] | null;
}

/** What is kept while it is on. */
interface Session {
    offs: (() => void)[];
    frame: number;
    work: Work | null;
    entries: ReturnType<typeof massEntriesNow> | null;
    drawn: DrawnMass | null;
    offset: Vec3;
    /** The whole model, kept through a selection: clearing one is as quick as making it. */
    whole: Scoped | null;
    scope: Scoped | null;
    /** The categories in `whole`. */
    present: MassCategoryKey[];
}

let session: Session | null = null;

/** Follow the active plane until the function it returns is called. Called by the store, once at a time. */
export function startSectionMass(): () => void {
    session = {offs: [], frame: 0, work: null, entries: null, drawn: null, offset: [0, 0, 0], whole: null, scope: null, present: []};
    session.offs = [
        useSectionMassStore.subscribe((s, was) => void ((s.way !== was.way || s.partlySide !== was.partlySide) && ask("plane"))),
        useSectionStore.subscribe((s, was) => void ((s.planes !== was.planes || s.activeId !== was.activeId) && ask("plane"))),
        useSectionDragStore.subscribe(() => ask("plane")),
        useMassOverlayStore.subscribe((s, was) => void (s.included !== was.included && ask("plane"))),
        subscribeSelection(() => ask("scope")),
        // A model's masses and its drawing arrive one after the other, in either order.
        subscribeSectionBounds(() => ask("model")),
        useLineageStore.subscribe((s, was) => void (s.entries !== was.entries && ask("model"))),
        useFemConceptsStore.subscribe((s, was) => void ((s.masses !== was.masses || s.equipment !== was.equipment) && ask("model"))),
        useSceneFrameStore.subscribe((s, was) => void (s.offset !== was.offset && ask("model"))),
        showSectionMassMarkers(),
    ];
    ask("model");
    return () => {
        if (!session) return;
        for (const off of session.offs) off();
        if (session.frame) cancelAnimationFrame(session.frame);
        session = null;
    };
}

/** Look at it again in the next frame, however often it is asked before that. */
function ask(work: Work): void {
    if (!session) return;
    if (!session.work || ORDER.indexOf(work) > ORDER.indexOf(session.work)) session.work = work;
    session.frame ||= requestAnimationFrame(refreshSectionMass);
}

/** Work out what was asked for, now instead of in the next frame. Nothing while it is off. */
export function refreshSectionMass(): void {
    if (!session) return;
    if (session.frame) cancelAnimationFrame(session.frame);
    session.frame = 0;
    const work = session.work;
    session.work = null;
    if (!work) return;
    if (work === "model") session.entries = session.drawn = session.whole = session.scope = null;
    else if (work === "scope") session.scope = null;
    let result: SectionMassResult | null = null, failed: string | null = null;
    try {
        result = resultNow(session);
    } catch (e) {
        // Said in the panel instead of leaving the last numbers there as if they were of this plane.
        console.error("section mass: could not be worked out", e);
        failed = e instanceof Error ? e.message : String(e);
    }
    const was = useSectionMassStore.getState();
    if (result || was.result || failed !== was.failed) useSectionMassStore.setState({result, failed});
}

function resultNow(s: Session): SectionMassResult | null {
    const plane = massPlane();
    const box = sectionBounds();
    // Without a plane nothing is read; what was read is kept for when one comes.
    if (!plane || !box) return null;
    const {way, partlySide} = useSectionMassStore.getState();
    const drag = useSectionDragStore.getState().drag;
    const constant = drag?.id === plane.id ? drag.constant : plane.constant;
    const length = Math.hypot(...plane.normal) || 1;
    const upper = upperDirection(plane.normal);
    const facing = upper[0] * plane.normal[0] + upper[1] * plane.normal[1] + upper[2] * plane.normal[2] < 0 ? -1 : 1;
    const height = (-constant * facing) / length;

    readModel(s);
    s.scope ??= scopeNow(s);
    const scope = s.scope;
    const {drawn, offset} = s;
    if (!scope.sweep || scope.sweep.upper.some((v, k) => v !== upper[k])) {
        scope.sweep = new MassSweep(scope.parts, (i) => drawn!.shapeOf(scope.parts[i].object?.name ?? ""), upper, box, offset, scope.names !== null);
    }
    const ticks = useMassOverlayStore.getState().included;
    const included = massIncludedNow();
    if (!scope.overview || scope.included !== ticks) {
        const sums = emptyAccumulators();
        for (const p of scope.parts) sums[p.category].add(p.cog, p.mass);
        scope.overview = takeoffOf(sums, included, scope.names !== null);
        scope.included = ticks;
    }
    const cut: CutWay = way === "precise" ? "split" : way === "within" ? "neither" : partlySide === "upper" ? "above" : "below";
    return {
        planeId: plane.id,
        upper,
        position: height - (upper[0] * offset[0] + upper[1] * offset[1] + upper[2] * offset[2]),
        shown: !plane.enabled ? null : facing > 0 ? "above" : "below",
        otherPlanes: useSectionStore.getState().planes.filter((p) => p.enabled && p.id !== plane.id).length,
        way,
        partlySide,
        sides: scope.sweep.at(height, cut, included),
        overview: scope.overview,
        present: s.present,
        withoutMass: scope.withoutMass,
    };
}

function readModel(s: Session): void {
    if (s.entries && s.drawn) return;
    const entries = (s.entries = massEntriesNow());
    const o = useSceneFrameStore.getState().offset;
    s.offset = o ? [o[0], o[1], o[2]] : [0, 0, 0];
    const sources: MassSource[] = [];
    const weighed = new Set<string>(entries.objects.map((e) => e.name));
    for (const e of [...entries.massGlyphs, ...entries.equipmentGlyphs]) if (e.name) weighed.add(e.name);
    for (const {cad} of useLineageStore.getState().entries.values()) {
        if (cad) sources.push({fileName: cad.fileName, ignores: (name) => cad.metadataByName.get(name)?.type === "weld"});
    }
    s.drawn = drawnMass(entries.objects, sources, (name) => weighed.has(name), activeViewport(), s.offset);
}

function scopeNow(s: Session): Scoped {
    if (!s.whole) {
        s.whole = scopeOf(s, null);
        s.present = [...new Set(s.whole.parts.map((p) => p.category))];
    }
    const names = massScopeNow();
    return names ? scopeOf(s, names) : s.whole;
}

function scopeOf(s: Session, names: ReadonlySet<string> | null): Scoped {
    let withoutMass = 0;
    if (!names) withoutMass = s.drawn!.withoutMass.size;
    else for (const name of s.drawn!.withoutMass) if (names.has(name)) withoutMass++;
    return {parts: massParts({...s.entries!, selectedNames: names}), names, withoutMass, sweep: null, overview: null, included: null};
}
