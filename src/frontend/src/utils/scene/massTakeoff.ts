// The mass-and-COG overview's own take-off: pure maths over whatever raw mass data the scene
// holds now (an object's own object_metadata `mass`/`cog`, and the loaded models' FemConcepts
// `masses[]`/`equipment[]` glyphs -- see `@/state/massStore`, which gathers those and calls this).
//
// Scoped to a selection of object NAMES when one is given (the 3D selection, resolved to names
// through id_hierarchy -- the same path `@/utils/scene/colorBy.ts` reads a selection through),
// else the whole model. Six categories, each independently switched on or off (`included`): the
// total and its COG are the mass-weighted sum of the switched-on categories only -- "untick
// everything except plates and beams" must change both numbers, not just hide a row.
//
// What counts, once and in which category, is decided in one place (`massParts`); the overview adds
// those parts up (`massTakeoff`), and so do the two sides of a section plane (`./massSweep.ts`), in
// the same accumulators and with the same ticks (`takeoffOf`). The sides therefore add up to the
// overview, whatever is selected or ticked.
//
// No three.js, no zustand: a plain function of plain data, so it is unit-testable without a DOM.

export type Vec3 = readonly [number, number, number];

export type MassCategoryKey = "beams" | "plates" | "equipment" | "pointMasses" | "designMasses" | "other";

export const MASS_CATEGORY_DEFS: ReadonlyArray<{key: MassCategoryKey; label: string}> = [
    {key: "beams", label: "Beams"},
    {key: "plates", label: "Plates"},
    {key: "equipment", label: "Equipment"},
    {key: "pointMasses", label: "Point masses"},
    {key: "designMasses", label: "Design masses"},
    {key: "other", label: "Other"},
];

/** object_metadata's `type` discriminator -> the mass overlay's category. Anything object_metadata
 *  never gives a mass/cog for (welds, FEA elements, ...) never reaches this: see `objectMassEntries`
 *  in `@/state/massStore`. */
export function categoryOfObjectType(type: string | undefined): MassCategoryKey {
    switch (type) {
        case "Beam":
            return "beams";
        case "Plate":
        case "PlateCurved":
            return "plates";
        case "Shape":
            // An equipment placeholder or other mass-carrying Shape (object_metadata.py's
            // shape_metadata): there is no finer discriminator on the CAD side, so every one of
            // these is counted as Equipment -- the common case a procedural model's own "Shape
            // with a mass" actually is.
            return "equipment";
        default:
            return "other";
    }
}

/** A `MassGlyph.kind` -> the mass overlay's category; missing/unknown kind is a plain point mass
 *  (the producer's `MassPoint.metadata["mass_kind"]` left unset -> "point"). */
export function categoryOfMassGlyphKind(kind: string | undefined): MassCategoryKey {
    if (kind === "equipment") return "equipment";
    if (kind === "design") return "designMasses";
    return "pointMasses";
}

/** A mass-carrying object read off object_metadata (a Beam/Plate/Shape entry with a resolved
 *  `mass` + `cog`). */
export interface MassObjectEntry {
    name: string;
    type: string | undefined;
    /** kg */
    mass: number;
    cog: Vec3;
    /** The file it is in: its mesh is read from that model, not from a second copy of it. */
    source?: string;
    /** A beam's two end points, when the file states them. */
    axis?: readonly [Vec3, Vec3];
}

/** A FemConcepts mass-point glyph, flattened to what the take-off needs. */
export interface MassGlyphEntry {
    name?: string;
    kind?: string;
    /** kg */
    mass: number;
    cog: Vec3;
}

/** A FemConcepts equipment glyph, flattened to what the take-off needs (its COG already resolved
 *  -- `@/utils/fem/femTakeoff`'s `equipmentCog`, box centre when the glyph carries none of its own). */
export interface EquipmentEntry {
    name?: string;
    /** kg */
    mass: number;
    cog: Vec3;
    /** Its box where it stands, in model coordinates: one corner and the three edges from it. */
    box?: {corner: Vec3; edges: readonly [Vec3, Vec3, Vec3]};
}

export interface MassTakeoffInput {
    objects: readonly MassObjectEntry[];
    massGlyphs: readonly MassGlyphEntry[];
    equipmentGlyphs: readonly EquipmentEntry[];
    /** Object/glyph names the current 3D selection resolves to; null = no selection (whole model).
     *  An object or glyph with no name (or a name outside this set) is left out of a scoped
     *  take-off -- there being no selection is the only way to see it. */
    selectedNames: ReadonlySet<string> | null;
    /** Whether each category counts toward the total/COG. A category missing from this is treated
     *  as included (so a category a caller never heard of yet still counts). */
    included: Readonly<Partial<Record<MassCategoryKey, boolean>>>;
}

export interface MassCategoryResult {
    key: MassCategoryKey;
    label: string;
    included: boolean;
    count: number;
    /** kg */
    mass: number;
    cog: Vec3 | null;
}

export interface MassTakeoffResult {
    categories: readonly MassCategoryResult[];
    /** kg, of the switched-on categories only. */
    totalMass: number;
    totalCog: Vec3 | null;
    /** True when `selectedNames` scoped this take-off to a selection. */
    scoped: boolean;
}

/** One thing the take-off counts: an entry in scope, once, with a mass. */
export interface MassPart {
    category: MassCategoryKey;
    /** kg, above 0 */
    mass: number;
    cog: Vec3;
    /** What it was made of: a point mass has neither. */
    object?: MassObjectEntry;
    equipment?: EquipmentEntry;
}

/** Mass, moment and number of the parts of one category. */
export class MassAccumulator {
    mass = 0;
    moment: [number, number, number] = [0, 0, 0];
    count = 0;

    /** `count` is 0 for the share of a part that is counted elsewhere (one a plane splits). */
    add(cog: Vec3, mass: number, count = 1): void {
        this.mass += mass;
        for (let i = 0; i < 3; i++) this.moment[i] += cog[i] * mass;
        this.count += count;
    }

    /** Null without a mass worth a centre. `origin` is what the moments are about. */
    cog(origin: Vec3 = [0, 0, 0]): Vec3 | null {
        if (this.mass <= 1e-9) return null;
        return [this.moment[0] / this.mass + origin[0], this.moment[1] / this.mass + origin[1], this.moment[2] / this.mass + origin[2]];
    }
}

export type MassAccumulators = Record<MassCategoryKey, MassAccumulator>;

export function emptyAccumulators(): MassAccumulators {
    return {
        beams: new MassAccumulator(),
        plates: new MassAccumulator(),
        equipment: new MassAccumulator(),
        pointMasses: new MassAccumulator(),
        designMasses: new MassAccumulator(),
        other: new MassAccumulator(),
    };
}

/** What `input` counts: every entry in scope that has a mass, once each, in its category. The ticks
 *  (`included`) are not looked at: they decide what a total adds up, not what there is. */
export function massParts(input: Omit<MassTakeoffInput, "included">): MassPart[] {
    const {selectedNames} = input;
    const inScope = (name: string | undefined): boolean => {
        if (!selectedNames) return true;
        return name != null && selectedNames.has(name);
    };

    // Names already carried by a glyph (point mass / equipment / design mass). A glyph is the
    // producer's canonical source for a mass point's contribution -- an object_metadata entry
    // sharing its name would double it, which is exactly what an older GLB (built before the
    // producer stopped writing mass/cog for a MassPoint) still does. Skipping it here as well
    // means an old file self-heals in the viewer without a re-export.
    const glyphNames = new Set<string>();
    for (const e of input.equipmentGlyphs) if (e.name) glyphNames.add(e.name);
    for (const m of input.massGlyphs) if (m.name) glyphNames.add(m.name);

    const parts: MassPart[] = [];
    const weighs = (mass: number): boolean => Number.isFinite(mass) && mass > 0;
    for (const o of input.objects) {
        if (!inScope(o.name)) continue;
        if (o.name != null && glyphNames.has(o.name)) continue;
        if (weighs(o.mass)) parts.push({category: categoryOfObjectType(o.type), mass: o.mass, cog: o.cog, object: o});
    }
    for (const e of input.equipmentGlyphs) {
        if (inScope(e.name) && weighs(e.mass)) parts.push({category: "equipment", mass: e.mass, cog: e.cog, equipment: e});
    }
    for (const m of input.massGlyphs) {
        if (inScope(m.name) && weighs(m.mass)) parts.push({category: categoryOfMassGlyphKind(m.kind), mass: m.mass, cog: m.cog});
    }
    return parts;
}

/** The take-off of what `acc` added up: per category (every one, whatever `included` says), and in
 *  total for the switched-on ones. `origin` is what the accumulators' moments are about. */
export function takeoffOf(
    acc: MassAccumulators,
    included: MassTakeoffInput["included"],
    scoped: boolean,
    origin: Vec3 = [0, 0, 0],
): MassTakeoffResult {
    const total = new MassAccumulator();
    const categories: MassCategoryResult[] = MASS_CATEGORY_DEFS.map(({key, label}) => {
        const a = acc[key];
        const on = included[key] ?? true;
        if (on && a.mass > 0) {
            total.mass += a.mass;
            for (let i = 0; i < 3; i++) total.moment[i] += a.moment[i];
        }
        return {key, label, included: on, count: a.count, mass: a.mass, cog: a.cog(origin)};
    });
    return {categories, totalMass: total.mass, totalCog: total.cog(origin), scoped};
}

/** The take-off of `input`: per-category totals/COG (every category, whatever `included` says --
 *  a caller draws every row and dims the unticked ones), and the overall total/COG of the
 *  switched-on categories. */
export function massTakeoff(input: MassTakeoffInput): MassTakeoffResult {
    const acc = emptyAccumulators();
    for (const p of massParts(input)) acc[p.category].add(p.cog, p.mass);
    return takeoffOf(acc, input.included, input.selectedNames != null);
}
