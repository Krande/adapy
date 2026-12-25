// The selection outline, shared by both viewports: a white ring around the union silhouette of what
// is selected, drawn over everything (no depth test), so a selection behind other geometry still
// shows where it is.
//
// How it is drawn, on either renderer:
//   1. MASK: the selected, shown triangles into a one-channel target (1 = covered), no depth test,
//      clipped by the section planes. Redrawn only when the selection, what is hidden, the camera,
//      the planes or the size changed.
//   2. ROW DISTANCE: per pixel, how far (in whole pixels, up to the outline's reach) the nearest mask
//      pixel is on the same row. Redone only when the mask was.
//   3. RING: per pixel outside the mask, the distance to the nearest mask pixel from the row
//      distances of the column around it (an exact Euclidean distance, two short 1-D scans instead
//      of a 2-D neighbourhood), and the outline colour where that is within the outline's width,
//      anti-aliased on its outer side. Blended over the frame every time the frame is drawn.
// Nothing runs while nothing is selected.
//
// The GLSL below is the three.js viewport's; the three.js-free viewport has the same passes in WGSL
// (viewport/native/nativeSelectionOutline.ts). No three.js in this module.

/** Width of the outline in CSS pixels, at any device pixel ratio. */
export const OUTLINE_CSS_PX = 2;
/** The farthest the shaders scan (drawing-buffer pixels); the outline's reach is clamped to it. */
export const MAX_OUTLINE_REACH = 16;

/** The outline's width in drawing-buffer pixels, for `pxPerCss` drawing-buffer pixels per CSS pixel. */
export function outlineWidthPx(pxPerCss: number): number {
    const ratio = Number.isFinite(pxPerCss) && pxPerCss > 0 ? pxPerCss : 1;
    return Math.min(MAX_OUTLINE_REACH - 1, OUTLINE_CSS_PX * ratio);
}

/** How far the shaders scan for an outline `widthPx` wide: a pixel at distance d (pixel centres) from
 *  the mask is covered by 1 + width - d, so the ring ends a pixel past the width. */
export function outlineReach(widthPx: number): number {
    return Math.min(MAX_OUTLINE_REACH, Math.max(1, Math.ceil(widthPx + 1)));
}

/** A run of a batched mesh's index buffer: `count` indices from `start`. */
export interface IndexRun {
    start: number;
    count: number;
}

/**
 * The index runs of a batched mesh that go into the mask: its draw ranges that are selected and not
 * hidden, neighbours merged into one run (one draw call each). `starts`/`counts` are the draw ranges
 * sorted by start (`CustomBatchedMesh.getSortedSegments`). Empty when nothing of the mesh is.
 */
export function maskRuns(
    ids: ArrayLike<string>,
    starts: ArrayLike<number>,
    counts: ArrayLike<number>,
    selected: ReadonlySet<string>,
    hidden: ReadonlySet<string>,
): IndexRun[] {
    const out: IndexRun[] = [];
    if (selected.size === 0) return out;
    for (let i = 0; i < ids.length; i++) {
        const id = ids[i];
        const count = counts[i];
        if (count <= 0 || !selected.has(id) || hidden.has(id)) continue;
        const start = starts[i];
        const last = out[out.length - 1];
        if (last && last.start + last.count === start) last.count += count;
        else out.push({start, count});
    }
    return out;
}

/** Whether two numeric keys hold the same numbers. */
export function sameKey(a: ArrayLike<number> | null, b: ArrayLike<number>): boolean {
    if (!a || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
}

// The shaders, GLSL ES 3.00 without the `#version` line (three.js' RawShaderMaterial adds it for GLSL3).
// The full-screen passes draw one triangle that covers the view, from a `position` attribute of three 2-D corners.

export const FULLSCREEN_TRIANGLE = new Float32Array([-1, -1, 3, -1, -1, 3]);

export const FULLSCREEN_VERTEX = /* glsl */ `
precision highp float;
in vec2 position;
void main() {
    gl_Position = vec4(position, 0.0, 1.0);
}
`;

/** Pass 2: per pixel, the distance (whole pixels, 0 inside the mask) to the nearest mask pixel on
 *  its row, up to `uReach`; 255 for none. Stored as distance / 255 in a one-channel target. */
export const ROW_DISTANCE_FRAGMENT = /* glsl */ `
precision highp float;
precision highp int;
uniform highp sampler2D uMask;
uniform int uReach;
out vec4 fragColor;
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int width = textureSize(uMask, 0).x;
    int best = 255;
    for (int d = 0; d <= ${MAX_OUTLINE_REACH}; d++) {
        if (d > uReach) break;
        int xl = p.x - d;
        int xr = p.x + d;
        if ((xl >= 0 && texelFetch(uMask, ivec2(xl, p.y), 0).r > 0.5) ||
            (xr < width && texelFetch(uMask, ivec2(xr, p.y), 0).r > 0.5)) {
            best = d;
            break;
        }
    }
    fragColor = vec4(float(best) / 255.0, 0.0, 0.0, 1.0);
}
`;

/** Pass 3: the ring, `uColor` with straight alpha (blend src-alpha, one-minus-src-alpha). */
export const RING_FRAGMENT = /* glsl */ `
precision highp float;
precision highp int;
uniform highp sampler2D uRows;
uniform int uReach;
uniform float uWidth;
uniform vec3 uColor;
out vec4 fragColor;
float rowDistance(ivec2 q) {
    return floor(texelFetch(uRows, q, 0).r * 255.0 + 0.5);
}
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    if (rowDistance(p) < 0.5) discard; // inside the selection: its own fill shows
    int height = textureSize(uRows, 0).y;
    float best = 1e9;
    for (int d = -${MAX_OUTLINE_REACH}; d <= ${MAX_OUTLINE_REACH}; d++) {
        if (d < -uReach || d > uReach) continue;
        int y = p.y + d;
        if (y < 0 || y >= height) continue;
        float h = rowDistance(ivec2(p.x, y));
        if (h > 254.5) continue;
        float fd = float(d);
        best = min(best, h * h + fd * fd);
    }
    float alpha = clamp(uWidth + 1.0 - sqrt(best), 0.0, 1.0);
    if (alpha <= 0.0) discard;
    fragColor = vec4(uColor, alpha);
}
`;
