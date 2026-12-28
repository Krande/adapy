// A finished conversion whose result lacks something of its source, or states it less exactly:
// told in the toast until it is dismissed, and on the convert page's row.

import React from "react";
import { DismissButton } from "./buttons";
import type { ToastJob } from "./jobRows";

export const WarningLines: React.FC<{lines: readonly string[]}> = ({lines}) => (
    <ul className="text-amber-300 break-words text-[11px] leading-snug max-h-32 overflow-auto m-0 pl-4 list-disc">
        {lines.map((line) => (
            <li key={line}>{line}</li>
        ))}
    </ul>
);

export const WarningToast: React.FC<{job: ToastJob; onClear: () => void}> = ({job, onClear}) => (
    <div
        role="status"
        className="bg-gray-800 text-gray-100 rounded-sm shadow-lg px-3 py-2 text-xs border border-amber-700"
    >
        <div className="flex justify-between items-center gap-2 mb-1">
            <span className="truncate flex-1" title={job.sourceKey}>{job.sourceKey}</span>
            <span className="text-amber-300 shrink-0">Converted, with losses</span>
            <DismissButton onClick={onClear}/>
        </div>
        <WarningLines lines={job.warnings ?? []}/>
    </div>
);
