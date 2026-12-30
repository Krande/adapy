// Whether both viewports drew on the same graphics card. The browser names the card in another form for each:
// WebGL as "ANGLE (Maker, Card ...)", WebGPU as "maker architecture", often with no card at all.
import type {CardFacts} from "./types";

const SOFTWARE = /swiftshader|llvmpipe|lavapipe|softpipe|basic render|software|\bwarp\b/i;

const MAKERS: readonly (readonly [string, RegExp])[] = [
    ["NVIDIA", /nvidia|geforce|quadro|\brtx\b|\bgtx\b/i],
    ["AMD", /\bamd\b|radeon|\bati\b/i],
    ["Intel", /intel/i],
    ["Apple", /apple/i],
    ["Qualcomm", /qualcomm|adreno/i],
    ["Arm", /\barm\b|mali/i],
    ["Imagination", /imagination|img-tec|powervr/i],
    ["Samsung", /samsung|xclipse/i],
    ["Broadcom", /broadcom|videocore/i],
];

export function isSoftwareCard(name: string | null): boolean {
    return !!name && SOFTWARE.test(name);
}

export function cardMaker(name: string | null): string | null {
    return (name && MAKERS.find(([, says]) => says.test(name))?.[0]) || null;
}

/** The words of a card's name that tell one card of a maker from another: those with a digit, without the
 *  device number and the drawing interface ANGLE adds ("(0x00002206) Direct3D11 vs_5_0 ps_5_0, D3D11"). */
function models(name: string): Set<string> {
    const card = name.replace(/\(0x[0-9a-f]+\)/gi, " ").replace(/\b(direct3d|d3d|opengl|vulkan|vs_|ps_|metal-|gen-)[\w.]*(\s+(es\s+)?\d[\d.]*)?/gi, " ");
    return new Set(card.toLowerCase().split(/[^a-z0-9]+/).filter((w) => /\d/.test(w) && w.length > 1));
}

/** `different`: another maker, or software in one view only. `software`: no card in either view.
 *  `unknown` whenever the names do not settle it: the same maker is not the same card. */
export function compareCards(a: CardFacts, b: CardFacts): "same" | "different" | "software" | "unknown" {
    if (a.software !== b.software) return "different";
    if (a.software) return "software";
    const [makerA, makerB] = [cardMaker(a.name), cardMaker(b.name)];
    if (!makerA || !makerB) return "unknown";
    if (makerA !== makerB) return "different";
    const other = models(b.name!);
    for (const word of models(a.name!)) if (other.has(word)) return "same";
    return "unknown";
}
