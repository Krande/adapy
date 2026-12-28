import {create} from 'zustand';

export type ConvertStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled';

export interface ConversionJob {
    sourceKey: string;
    jobId: string;
    derivedKey: string;
    status: ConvertStatus;
    progress: number;
    stage: string;
    error: string | null;
    /** On a finished job: what the result lacks of its source, or states less exactly. The toast
     *  and the convert page show it until it is dismissed. */
    warnings?: string[];
    startedAt: number;
    /** The store key of the operation this job is one step of (`services/operationTracking`): the
     *  toast shows it as a row under that entry rather than as a toast of its own. */
    parent?: string;
    /** On an operation: its steps are not listed under it, only folded into its bar and stage. */
    collapsed?: boolean;
    /** The job runs under a time limit an admin may extend while it runs (a run's provider job). */
    extendable?: boolean;
}

type ConversionState = {
    jobs: Record<string, ConversionJob>;
    setJob: (sourceKey: string, job: ConversionJob) => void;
    clearJob: (sourceKey: string) => void;
};

export const useConversionStore = create<ConversionState>((set) => ({
    jobs: {},
    setJob: (sourceKey, job) =>
        set((s) => ({jobs: {...s.jobs, [sourceKey]: job}})),
    clearJob: (sourceKey) =>
        set((s) => {
            const next = {...s.jobs};
            delete next[sourceKey];
            return {jobs: next};
        }),
}));
