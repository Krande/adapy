// What NativeScene holds of a presentation (viewport/api/viewportPresentation.ts): the renderer's
// presentation mode, and what it is told of the sea, the light, the materials, the objects that have them and
// the models that float. Put on again after each load, since a model loaded again has other instances.
import type {WebRendererApi} from "@/viewport/adacpp/types";
import {MAX_FLOATING_BODIES, MAX_PRESENTATION_MATERIALS, type PresentationDescription} from "@/viewport/api/viewportPresentation";

/** What a presentation needs of the scene it is shown in. */
export interface PresentationHost {
    readonly renderer: WebRendererApi;
    /** The scene's offset: what to add to a z in the model's own coordinates for the renderer's world. */
    offsetZ(): number;
    /** Changes when a replacing load has emptied the renderer. */
    epoch(): number;
    /** The segments of the objects `ids` (all without them) of the model loaded from `model` and of
     *  everything below them; ids that name nothing go into `unresolved`. */
    segmentsOf(model: string, ids: readonly string[] | undefined, unresolved: string[]): ModelSegments;
    /** Everything drawn of the model loaded from `model` moves with floating body `body`; 0: it stands still. */
    setFloating(model: string, body: number): void;
    /** `indices` where the renderer reads them, until the next thing staged. */
    stage(indices: readonly number[]): number;
}

interface ModelSegments {
    perInstance: ReadonlyMap<number, readonly number[]>;
    /** Whether the model they are of is still drawn. */
    onScreen(): boolean;
}

export class NativePresentation {
    private spec: PresentationDescription | null = null;
    private missing: string[] = [];
    /** What the renderer was told last, as text: it keeps it, on or off and over a load. */
    private readonly sent = {appearance: "", ocean: "", materials: ""};
    private painted: ModelSegments[] = [];
    /** The host's epoch `painted` is of. */
    private epoch = 0;
    /** The body each floating model moves with, by its source name. */
    private bodies: ReadonlyMap<string, number> = new Map();

    constructor(private readonly host: PresentationHost) {}

    /** Whether the renderer has the presentation mode at all (an older module does not). */
    get available(): boolean {
        const r = this.host.renderer;
        return !!(r.setPresentationMode && r.setOcean && r.setAppearance);
    }

    /** What is shown; null when nothing is. */
    get shown(): PresentationDescription | null {
        return this.spec;
    }

    /** Whether there is a sea, which moves and brings its own background and sky. */
    get hasOcean(): boolean {
        return !!this.spec?.ocean;
    }

    get unresolved(): readonly string[] {
        return this.missing;
    }

    /** The body the model loaded from `model` floats with; 0 when it stands still. */
    bodyOf(model: string): number {
        return this.bodies.get(model) ?? 0;
    }

    /** Show `spec`, in place of what was shown. */
    show(spec: PresentationDescription): void {
        const before = this.spec;
        this.spec = spec;
        this.settings(spec);
        if (spec.objects !== before?.objects) this.paint();
        this.float(spec);
        // Last, so the first picture is already the right one.
        if (!before) this.host.renderer.setPresentationMode!(true);
    }

    hide(): void {
        if (!this.spec) return;
        this.spec = null;
        this.missing = [];
        this.unpaint();
        this.float(null);
        this.host.renderer.setPresentationMode!(false);
    }

    /** The models on screen changed: their objects are other segments, and the scene may stand elsewhere. */
    modelsChanged(): void {
        if (!this.spec) return;
        this.settings(this.spec);
        this.paint();
        for (const [model, body] of this.bodies) this.host.setFloating(model, body);
    }

    private float(spec: PresentationDescription | null): void {
        const before = this.bodies;
        const bodies = new Map<string, number>();
        for (const {model, body = 1} of (spec?.ocean && spec.floating) || []) {
            bodies.set(model, Math.min(MAX_FLOATING_BODIES, Math.max(1, Math.round(body))));
        }
        this.bodies = bodies;
        for (const model of new Set([...before.keys(), ...bodies.keys()])) {
            const body = this.bodyOf(model);
            if (body !== (before.get(model) ?? 0)) this.host.setFloating(model, body);
        }
    }

    private settings(spec: PresentationDescription): void {
        const r = this.host.renderer;
        const dz = this.host.offsetZ();
        const level = spec.ocean?.levelZ ?? 0;
        // The sun before the sea, whose sky is made for it.
        this.tell(
            "appearance",
            spec.appearance
                ? {...spec.appearance, realistic: true, waterlineZ: (spec.appearance.waterlineZ ?? level) + dz}
                : {realistic: false},
            (value) => r.setAppearance!(value),
        );
        this.tell("ocean", spec.ocean ? {...spec.ocean, enabled: true, levelZ: level + dz} : {enabled: false}, (value) =>
            r.setOcean!(value),
        );
        this.tell("materials", (spec.materials ?? []).slice(0, MAX_PRESENTATION_MATERIALS), (value) =>
            r.setSteelMaterials?.(value),
        );
    }

    private tell<T>(key: keyof NativePresentation["sent"], value: T, send: (value: T) => void): void {
        const text = JSON.stringify(value);
        if (text === this.sent[key]) return;
        send(value);
        this.sent[key] = text;
    }

    private paint(): void {
        this.unpaint();
        this.missing = [];
        this.epoch = this.host.epoch();
        for (const {model, ids, material, roughness} of this.spec?.objects ?? []) {
            const segments = this.host.segmentsOf(model, ids, this.missing);
            this.look(segments, material, roughness);
            this.painted.push(segments);
        }
    }

    /** Every segment painted here has the model's own look again. */
    private unpaint(): void {
        const painted = this.painted;
        this.painted = [];
        // A replacing load, or an unload, took the instances with it, and their numbers may be another's now.
        if (this.epoch !== this.host.epoch()) return;
        for (const segments of painted) if (segments.onScreen()) this.look(segments, -1, -1);
    }

    private look({perInstance}: ModelSegments, material?: number, roughness?: number): void {
        const r = this.host.renderer;
        for (const [instance, list] of perInstance) {
            if (material !== undefined) r.setSegmentMaterial?.(instance, this.host.stage(list), list.length, material);
            if (roughness !== undefined) r.setSegmentFinish?.(instance, this.host.stage(list), list.length, roughness);
        }
    }
}
