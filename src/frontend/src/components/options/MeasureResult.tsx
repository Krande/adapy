import React from "react";

import {cardSentence, costTables, orderSentence, resultText, speedSentence, viewFactRows} from "@/utils/viewCost/resultText";
import {VIEW_NAMES, type BothViews} from "@/utils/viewCost/types";
import {measureButton} from "./MeasureViews";

/** A measurement of both viewports. The views stand side by side, and one under the other where the panel is narrow. */
const MeasureResult: React.FC<{result: BothViews}> = ({result}) => {
    const {views, notMeasured} = result;
    const text = React.useMemo(() => resultText(result), [result]);
    const [copied, setCopied] = React.useState<"no" | "yes" | "refused">("no");
    const byHand = React.useRef<HTMLTextAreaElement>(null);
    const canShare = typeof navigator !== "undefined" && typeof navigator.share === "function";

    React.useEffect(() => {
        if (copied !== "refused") return;
        byHand.current?.focus();
        byHand.current?.select();
    }, [copied]);

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(text);
            setCopied("yes");
        } catch {
            setCopied("refused"); // no clipboard on this page, or not allowed
        }
    };
    const share = () => void navigator.share({text}).catch(() => undefined); // put away by the user

    const cards = cardSentence(views);
    const order = orderSentence(views);
    const speed = speedSentence(views);
    const tables = costTables(views);
    return (
        <div className="@container space-y-3 text-xs" data-testid="measure-result">
            {cards && <p className="text-amber-300">{cards}</p>}
            {notMeasured && <p className="text-amber-300">{notMeasured}</p>}
            {order && <p className="text-gray-300">{order}</p>}
            <div className="grid grid-cols-1 gap-3 @lg:grid-cols-2">
                {/* Side by side, the four parts of a view share their rows with the other's: the numbers line up. */}
                {views.map((v, at) => (
                    <section key={v.view} aria-label={VIEW_NAMES[v.view]} className="min-w-0 space-y-2 @lg:row-span-4 @lg:grid @lg:grid-rows-subgrid @lg:items-start">
                        <h4 className="text-sm font-semibold">{VIEW_NAMES[v.view]}</h4>
                        <dl className="space-y-0.5">
                            {viewFactRows(v).map(([label, value]) => (
                                <div key={label} className="flex justify-between gap-3">
                                    <dt className="shrink-0 text-gray-400">{label}</dt>
                                    <dd className="min-w-0 text-right [overflow-wrap:anywhere]">{value}</dd>
                                </div>
                            ))}
                        </dl>
                        {tables.map(({title, rows}) => (
                            <table key={title} className="w-full">
                                <caption className="pb-1 text-left text-gray-300">{title}</caption>
                                <tbody>
                                    {rows.map(({label, cells}) => (
                                        <tr key={label} className="border-t border-gray-700">
                                            <th scope="row" className="py-0.5 pr-3 text-left font-normal text-gray-400">{label}</th>
                                            <td className="py-0.5 text-right tabular-nums">{cells[at]}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        ))}
                    </section>
                ))}
            </div>
            {speed && <p className="text-amber-300">{speed}</p>}
            <div className="flex flex-wrap items-center gap-2">
                <button type="button" className={measureButton} onClick={() => void copy()}>Copy</button>
                {canShare && <button type="button" className={measureButton} onClick={share}>Share</button>}
                <span role="status">{copied === "yes" ? "Copied." : copied === "refused" ? "The browser refused the clipboard: copy the selected text." : ""}</span>
            </div>
            {copied === "refused" && (
                <textarea ref={byHand} readOnly value={text} rows={8} aria-label="The result as text" className="w-full rounded-sm bg-gray-900 p-2 font-mono text-xs no-drag"/>
            )}
        </div>
    );
};

export default MeasureResult;
