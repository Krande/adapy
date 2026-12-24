import React, {useEffect, useImperativeHandle, useRef, useState} from "react";

// Mark up a capture of the 3D view before attaching it to feedback: a red pen or a red box over the
// image, undo, clear. Lean on purpose: what is wrong is circled, the words go in the notes. Its host
// draws the buttons that attach the picture or go back, and holds the strokes, so it knows what
// going back would lose.

export type MarkupTool = "pen" | "box";

export interface Stroke {
    tool: MarkupTool;
    /** Image pixels. A pen: its points; a box: two corners. */
    points: {x: number; y: number}[];
}

/** Draw `strokes` over `ctx` (image pixels). Pure drawing: the editor and its export share it. */
export function drawStrokes(ctx: CanvasRenderingContext2D, strokes: readonly Stroke[], scale = 1): void {
    ctx.strokeStyle = "#ff2d2d";
    ctx.lineWidth = Math.max(3, 4 * scale);
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    for (const s of strokes) {
        if (s.points.length < 2) continue;
        ctx.beginPath();
        if (s.tool === "box") {
            const [a, b] = [s.points[0], s.points[s.points.length - 1]];
            ctx.rect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
        } else {
            ctx.moveTo(s.points[0].x, s.points[0].y);
            for (const p of s.points.slice(1)) ctx.lineTo(p.x, p.y);
        }
        ctx.stroke();
    }
}

export interface MarkupHandle {
    /** The capture with what was drawn on it, as a PNG data URL. */
    picture: () => string;
}

export const MarkupEditor: React.FC<{
    src: string;
    strokes: readonly Stroke[];
    onStrokes: (next: readonly Stroke[]) => void;
    ref?: React.Ref<MarkupHandle>;
}> = ({src, strokes, onStrokes, ref}) => {
    const canvasRef = useRef<HTMLCanvasElement>(null);
    const [img, setImg] = useState<HTMLImageElement | null>(null);
    const [tool, setTool] = useState<MarkupTool>("box");
    const drawing = useRef<Stroke | null>(null);

    useEffect(() => {
        const i = new Image();
        i.onload = () => setImg(i);
        i.src = src;
    }, [src]);

    const paint = (extra?: Stroke | null) => {
        const c = canvasRef.current;
        if (!c || !img) return;
        const ctx = c.getContext("2d");
        if (!ctx) return;
        ctx.drawImage(img, 0, 0);
        drawStrokes(ctx, extra ? [...strokes, extra] : strokes, img.naturalWidth / 960);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
    useEffect(() => paint(), [img, strokes]);

    useImperativeHandle(ref, () => ({
        picture: () => {
            // Nothing drawn, or the capture not on the canvas yet: the capture as it is.
            if (!strokes.length || !img || !canvasRef.current) return src;
            paint();
            return canvasRef.current.toDataURL("image/png");
        },
    }));

    const at = (e: React.PointerEvent<HTMLCanvasElement>) => {
        const r = e.currentTarget.getBoundingClientRect();
        const c = e.currentTarget;
        return {x: ((e.clientX - r.left) / r.width) * c.width, y: ((e.clientY - r.top) / r.height) * c.height};
    };

    return (
        <div className="space-y-2" data-markup-editor="">
            <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-gray-300">Mark what is wrong:</span>
                {(["box", "pen"] as const).map((t) => (
                    <button
                        key={t}
                        type="button"
                        onClick={() => setTool(t)}
                        aria-pressed={tool === t}
                        data-markup-tool={t}
                        className={`rounded-sm px-2 py-0.5 ${tool === t ? "bg-red-700 text-white" : "bg-gray-700 text-gray-200"}`}
                    >
                        {t === "box" ? "Box" : "Pen"}
                    </button>
                ))}
                <button type="button" className="rounded-sm bg-gray-700 px-2 py-0.5 text-gray-200 disabled:opacity-50" disabled={!strokes.length} onClick={() => onStrokes(strokes.slice(0, -1))}>
                    Undo
                </button>
                <button type="button" className="rounded-sm bg-gray-700 px-2 py-0.5 text-gray-200 disabled:opacity-50" disabled={!strokes.length} onClick={() => onStrokes([])}>
                    Clear
                </button>
            </div>
            <canvas
                ref={canvasRef}
                // Takes the focus on a press, so Escape still reaches the dialog after drawing.
                tabIndex={-1}
                aria-label="The captured view: draw on it with the pointer"
                width={img?.naturalWidth ?? 960}
                height={img?.naturalHeight ?? 540}
                className="w-full cursor-crosshair outline-hidden touch-none rounded-sm border border-gray-600"
                onPointerDown={(e) => {
                    e.currentTarget.setPointerCapture(e.pointerId);
                    drawing.current = {tool, points: [at(e)]};
                }}
                onPointerMove={(e) => {
                    const d = drawing.current;
                    if (!d) return;
                    if (d.tool === "box") d.points = [d.points[0], at(e)];
                    else d.points.push(at(e));
                    paint(d);
                }}
                onPointerUp={() => {
                    const d = drawing.current;
                    drawing.current = null;
                    if (d && d.points.length > 1) onStrokes([...strokes, d]);
                }}
            />
        </div>
    );
};
