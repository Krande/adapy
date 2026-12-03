// The provider options panel's choices jobs, kept OUTSIDE the panel.
//
// WHY. A choices job can run for many minutes -- a provider surveying a large source -- and the
// panel used to own it: it polled for 15 minutes, then gave up, and a job that finished a minute
// later was lost; closing the panel lost it at once; and opening the panel again started a SECOND
// job for the same collection. Here a job belongs to (collection, provider): starting one while
// one runs attaches to it, a wait that gives up leaves it "still running" with a "check again",
// opening the panel resumes waiting, and the answer is saved as the listing when it arrives --
// whether or not anyone is watching. Running jobs are also remembered in the browser's storage, so
// a reload finds them.
//
// NEVER AN EMPTY SAVE. A job that fails, or finishes without `option_choices`, leaves the saved
// listing as it was and says why: its status, its error, its warnings.
//
// Pure apart from the injected deps, so it runs under plain node.

import {
  awaitOptionChoices,
  startOptionChoices,
  type CollectionRequestDeps,
  type OptionChoicesJob,
  type OptionChoicesOutcome,
} from "@/assets/collectionRequest";
import { readChoicesSummary, type ChoicesAnswer } from "@/assets/providerOptions";
import type { AssetCollectionRequest } from "@/services/assetScopeCollections";

/** Where one (collection, provider)'s choices job stands. */
export type ChoicesRun =
  | { phase: "running"; job: OptionChoicesJob | null; stage: string | null }
  /** The last wait gave up; the job was not cancelled and may still finish. */
  | { phase: "stalled"; job: OptionChoicesJob; status: string; message: string }
  | { phase: "failed"; job: OptionChoicesJob | null; message: string; warnings: readonly string[] }
  | { phase: "done"; job: OptionChoicesJob; answer: ChoicesAnswer & { options: NonNullable<ChoicesAnswer["options"]> }; at: string; saveError: string | null };

export interface ChoicesJobsDeps {
  /** Save a good answer as the collection's listing for the provider. */
  save(collection: string, providerId: string, answer: ChoicesAnswer & { options: NonNullable<ChoicesAnswer["options"]> }): Promise<void>;
  /** Somewhere to remember running jobs across reloads (`localStorage`); absent, memory only. */
  storage?: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
  now?: () => number;
  /** One wait's length; `OPTION_CHOICES_WAIT_MS` when absent. */
  waitMs?: number;
}

const STORAGE_KEY = "ada.assets.choicesJobs@1";

export function choicesKey(collection: string, providerId: string): string {
  return `${collection.toLowerCase()}|${providerId}`;
}

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function isJob(v: unknown): v is OptionChoicesJob {
  if (!v || typeof v !== "object") return false;
  const j = v as Record<string, unknown>;
  return typeof j.jobId === "string" && typeof j.derivedKey === "string" && typeof j.scope === "string";
}

/** What a finished wait means for the panel. Exported for the tests. */
export function runOfOutcome(job: OptionChoicesJob, out: OptionChoicesOutcome): ChoicesRun {
  if (out.state === "running") {
    return {
      phase: "stalled",
      job,
      status: out.status,
      message: `The choices job (${job.jobId}) is still ${out.status}. It was not cancelled: check again later, or reopen this panel, and its answer is picked up.`,
    };
  }
  const answer = readChoicesSummary(out.summary);
  if (out.state === "failed") {
    return {
      phase: "failed",
      job,
      message: `The choices job ${out.status}${out.error ? `: ${out.error}` : ""}. The saved listing was kept.`,
      warnings: answer.warnings,
    };
  }
  if (!answer.options) {
    const why = out.summary === undefined || out.summary === null ? "left no readable summary" : "answered no option_choices";
    return {
      phase: "failed",
      job,
      message: `The choices job finished (done) but ${why}, so there was nothing to list. The saved listing was kept.`,
      warnings: answer.warnings,
    };
  }
  return { phase: "done", job, answer: answer as ChoicesAnswer & { options: NonNullable<ChoicesAnswer["options"]> }, at: "", saveError: null };
}

export interface ChoicesJobs {
  get(key: string): ChoicesRun | undefined;
  subscribe(listener: () => void): () => void;
  /** Start a job -- or, while one runs for the same collection and provider, attach to it. */
  start(
    deps: CollectionRequestDeps,
    scope: string,
    collection: string,
    providerId: string,
    req: AssetCollectionRequest,
    refresh?: Readonly<Record<string, unknown>> | null,
  ): Promise<ChoicesRun>;
  /** Wait for a known job again: a stalled one, or one remembered from before a reload. No-op
   *  (the current run) when nothing is known or a wait is already under way. */
  resume(deps: CollectionRequestDeps, collection: string, providerId: string): Promise<ChoicesRun | undefined>;
}

export function createChoicesJobs(jobDeps: ChoicesJobsDeps): ChoicesJobs {
  const runs = new Map<string, ChoicesRun>();
  const waits = new Map<string, Promise<ChoicesRun>>();
  const listeners = new Set<() => void>();
  const now = jobDeps.now ?? (() => Date.now());

  const remembered = (): Record<string, OptionChoicesJob> => {
    try {
      const raw = jobDeps.storage?.getItem(STORAGE_KEY);
      const parsed: unknown = raw ? JSON.parse(raw) : {};
      const out: Record<string, OptionChoicesJob> = {};
      if (parsed && typeof parsed === "object") {
        for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) if (isJob(v)) out[k] = v;
      }
      return out;
    } catch {
      return {};
    }
  };
  const remember = (key: string, job: OptionChoicesJob | null) => {
    if (!jobDeps.storage) return;
    try {
      const all = remembered();
      if (job) all[key] = job;
      else delete all[key];
      if (Object.keys(all).length) jobDeps.storage.setItem(STORAGE_KEY, JSON.stringify(all));
      else jobDeps.storage.removeItem(STORAGE_KEY);
    } catch {
      // Best effort: memory still holds it for this page.
    }
  };

  const set = (key: string, run: ChoicesRun) => {
    runs.set(key, run);
    for (const l of [...listeners]) l();
  };

  const waitFor = (deps: CollectionRequestDeps, key: string, collection: string, providerId: string, job: OptionChoicesJob) => {
    const pending = (async (): Promise<ChoicesRun> => {
      set(key, { phase: "running", job, stage: null });
      const staged: CollectionRequestDeps = {
        ...deps,
        onStage: (s) => {
          deps.onStage?.(s);
          const cur = runs.get(key);
          if (cur?.phase === "running") set(key, { ...cur, stage: s });
        },
      };
      let run: ChoicesRun;
      try {
        run = runOfOutcome(job, await awaitOptionChoices(staged, job, jobDeps.waitMs));
      } catch (e) {
        // The status itself could not be read (the job is unknown to the server, say).
        run = { phase: "failed", job, message: `Could not follow the choices job (${job.jobId}): ${message(e)}. The saved listing was kept.`, warnings: [] };
      }
      if (run.phase === "done") {
        let saveError: string | null = null;
        try {
          await jobDeps.save(collection, providerId, run.answer);
        } catch (e) {
          saveError = message(e);
        }
        run = { ...run, at: new Date(now()).toISOString(), saveError };
      }
      if (run.phase !== "stalled") remember(key, null);
      set(key, run);
      return run;
    })();
    waits.set(key, pending);
    void pending.finally(() => {
      if (waits.get(key) === pending) waits.delete(key);
    });
    return pending;
  };

  return {
    get: (key) => runs.get(key),
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    async start(deps, scope, collection, providerId, req, refresh) {
      const key = choicesKey(collection, providerId);
      // Attach, never duplicate: a wait under way, a job that outlasted the last wait, or one
      // remembered from before a reload is the job to follow.
      const waiting = waits.get(key);
      if (waiting) return waiting;
      const known = runs.get(key);
      const job = known?.phase === "stalled" ? known.job : remembered()[key];
      if (job) return waitFor(deps, key, collection, providerId, job);

      set(key, { phase: "running", job: null, stage: null });
      let started: OptionChoicesJob;
      const pending = (async () => {
        try {
          started = await startOptionChoices(deps, scope, req, collection, refresh);
        } catch (e) {
          const run: ChoicesRun = { phase: "failed", job: null, message: `Could not start the choices job: ${message(e)}. The saved listing was kept.`, warnings: [] };
          set(key, run);
          return run;
        }
        remember(key, started);
        return waitFor(deps, key, collection, providerId, started);
      })();
      // Hold the slot while the job is being enqueued, so a second click cannot start another.
      waits.set(key, pending);
      void pending.finally(() => {
        if (waits.get(key) === pending) waits.delete(key);
      });
      return pending;
    },
    async resume(deps, collection, providerId) {
      const key = choicesKey(collection, providerId);
      const waiting = waits.get(key);
      if (waiting) return waiting;
      const known = runs.get(key);
      const job = known?.phase === "stalled" ? known.job : known ? undefined : remembered()[key];
      if (!job) return known;
      return waitFor(deps, key, collection, providerId, job);
    },
  };
}
