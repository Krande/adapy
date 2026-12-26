// A result field's name for people: "Mode shapes - Displacement" for Code_Aster's "modes___DEPL".
// The raw key stays the field's identity (and its tooltip); this is the label only.
//
// Code_Aster names a MED field by its result concept padded to 8 characters with "_", then the
// field ("modes___DEPL", "result2_DEPL", "stat____SIEF_ELGA"). Other solvers' keys fall back to
// their words: "___" / "_" become spaces, an all-capital word is lowered unless it is short (an
// abbreviation such as "U" or "RF").

const FIELDS: Readonly<Record<string, string>> = {
    DEPL: "Displacement",
    VITE: "Velocity",
    ACCE: "Acceleration",
    TEMP: "Temperature",
    REAC_NODA: "Reaction forces",
    FORC_NODA: "Nodal forces",
    SIEF_ELGA: "Stress (integration points)",
    SIEF_ELNO: "Stress (element nodes)",
    SIEF_NOEU: "Stress (nodes)",
    SIGM_ELGA: "Stress (integration points)",
    SIGM_ELNO: "Stress (element nodes)",
    SIGM_NOEU: "Stress (nodes)",
    SIEQ_ELGA: "Equivalent stress (integration points)",
    SIEQ_ELNO: "Equivalent stress (element nodes)",
    SIEQ_NOEU: "Equivalent stress (nodes)",
    EPSI_ELGA: "Strain (integration points)",
    EPSI_ELNO: "Strain (element nodes)",
    EPSI_NOEU: "Strain (nodes)",
    EFGE_ELNO: "Section forces (element nodes)",
    EFGE_NOEU: "Section forces (nodes)",
    VARI_ELGA: "Internal variables (integration points)",
    VARI_ELNO: "Internal variables (element nodes)",
    ERME_ELEM: "Error estimate",
};

const CONCEPTS: Readonly<Record<string, string>> = {
    modes: "Mode shapes",
    mode: "Mode shapes",
    stat: "Static",
    static: "Static",
};

/** A Code_Aster MED field name: an 8-character padded concept, then a field key. */
const ASTER = /^([A-Za-z][A-Za-z0-9]{0,7})_*$/;
const ASTER_FIELD = /^[A-Z]{4}(_[A-Z]{4})?$/;

function words(part: string): string {
    const text = part
        .split(/_+/)
        .filter(Boolean)
        .map((w) => (w.length > 3 && w === w.toUpperCase() ? w.toLowerCase() : w))
        .join(" ");
    return text.charAt(0).toUpperCase() + text.slice(1);
}

function concept(name: string): string {
    return CONCEPTS[name.toLowerCase()] ?? words(name);
}

/** The label of field ``raw``; ``raw`` itself when there is nothing to make readable. */
export function readableFieldName(raw: string): string {
    if (!raw) return raw;
    if (raw.length > 8) {
        const head = raw.slice(0, 8).match(ASTER);
        const field = raw.slice(8);
        if (head && ASTER_FIELD.test(field)) {
            return `${concept(head[1])} - ${FIELDS[field] ?? words(field)}`;
        }
    }
    if (FIELDS[raw]) return FIELDS[raw];
    if (!raw.includes("_")) return raw;
    const parts = raw.split(/_{2,}/).filter(Boolean);
    return parts.map((p, i) => FIELDS[p] ?? (i === 0 && parts.length > 1 ? concept(p) : words(p))).join(" - ");
}

/** Labels for fields listed together, by raw name: two that read the same say their raw name too. */
export function fieldLabels(raws: readonly string[]): ReadonlyMap<string, string> {
    const count = new Map<string, number>();
    for (const raw of new Set(raws)) {
        const label = readableFieldName(raw);
        count.set(label, (count.get(label) ?? 0) + 1);
    }
    return new Map(
        raws.map((raw) => {
            const label = readableFieldName(raw);
            return [raw, (count.get(label) ?? 0) > 1 && label !== raw ? `${label} (${raw})` : label];
        }),
    );
}
