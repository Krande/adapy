import React from "react";

// Small file-type glyph for storage rows: a document outline with a
// colour-coded fold, keyed on extension family. One SVG shape, colour
// carries the meaning — geometry (CAD sources), FEA models, FEA
// results, GLB view artefacts, profiles, fallback grey.
//
// Colours are deliberately muted so a long list doesn't turn into a
// fruit salad; the loaded-state blue tint on the filename stays the
// strongest signal in the row.

type Family = "geometry" | "fea-model" | "fea-object" | "fea-result" | "view" | "profile" | "other";

function familyOf(name: string): Family {
    const lower = name.toLowerCase();
    const ext = lower.slice(lower.lastIndexOf(".") + 1);
    switch (ext) {
        case "ifc":
        case "step":
        case "stp":
        case "sat":
            return "geometry";
        case "inp":
        case "fem":
        case "sif":
            return "fea-model";
        case "sin":
        case "rmed":
        case "med":
        case "frd":
        case "odb":
            return "fea-result";
        case "glb":
        case "gltf":
            return "view";
        case "prof":
            return "profile";
        // An ADA Studio FEA object (ada.fea/analysis@1): a mesh with its analysis settings.
        case "adafea":
            return "fea-object";
        default:
            return "other";
    }
}

const FAMILY_COLOR: Record<Family, string> = {
    geometry: "text-sky-400",
    "fea-model": "text-violet-400",
    "fea-object": "text-fuchsia-400",
    "fea-result": "text-emerald-400",
    view: "text-amber-400",
    profile: "text-rose-400",
    other: "text-gray-400",
};

const FileTypeIcon: React.FC<{name: string; className?: string}> = ({name, className = ""}) => (
    <svg
        width="14px"
        height="14px"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
        className={`shrink-0 ${FAMILY_COLOR[familyOf(name)]} ${className}`}
    >
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
        <polyline points="14 2 14 8 20 8"/>
        {familyOf(name) === "fea-object" && (
            // a beam on a support with a load arrow: the analysis, not just the mesh
            <g data-fea-object-icon>
                <line x1="7" y1="15" x2="17" y2="15"/>
                <polyline points="7 18 7 15 9 18"/>
                <line x1="15" y1="10" x2="15" y2="14"/>
                <polyline points="13.5 12.5 15 14 16.5 12.5"/>
            </g>
        )}
    </svg>
);

export default FileTypeIcon;
