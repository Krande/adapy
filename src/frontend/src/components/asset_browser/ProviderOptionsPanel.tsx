// The Sources tab's "Provider options" panel: the values a provider asks for that change what its
// requests for THIS collection fetch (`@/assets/providerOptions`), set once and sent with every
// request -- the tree and every node's geometry.
//
// Rendered from the provider's own declarations (`asset_request_options` naming entries of its
// `job_options`); where it declares a choices job, "List choices" runs it and a list option becomes
// checkboxes, each with the provider's description of what it adds. Core names no option.
//
// The choices job is followed by `@/assets/choicesJobs`, not by this panel: it may outlast the
// panel (and any one wait), a job that fails or answers nothing never replaces the saved listing,
// and "Survey again" sends the same job with the provider's refresh options (`refresh: true`
// unless its `asset_request_options.refresh` declares others).

import React, { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { choicesKey, type ChoicesJobs } from "@/assets/choicesJobs";
import type { CollectionRequestDeps } from "@/assets/collectionRequest";
import {
  surveyLine,
  type ChoicesSurvey,
  type ListedChoices,
  type OptionChoice,
  type ProviderOptionValues,
  type ProviderOptionsDoc,
} from "@/assets/providerOptions";
import type { PluginJobOption } from "@/components/admin/pluginOptionFields";
import { providerIdTitle } from "@/assets/providerNames";
import { DEFAULT_CHOICES_REFRESH, type AssetRequestOptions } from "@/services/assetScopeCollections";
import { useMeStore } from "@/state/meStore";
import { useProviderName } from "@/state/providerNamesStore";
import { choicesJobs, readProviderOptions, saveProviderOptions } from "@/services/providerOptions";

/** One shared "nothing stored" value, so a section's draft is not reset on every render. */
const NOTHING_SET: ProviderOptionValues = Object.freeze({});

const BTN = "px-1.5 py-0.5 rounded-sm border border-gray-600 text-gray-200 hover:bg-gray-700 disabled:opacity-50";

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function asList(v: unknown): string[] {
  if (Array.isArray(v)) return v.filter((x): x is string => typeof x === "string");
  return typeof v === "string" && v.trim() ? [v.trim()] : [];
}

/** What the list is shown with: the job's warnings and how current the provider's inventory is. */
interface ChoicesContext {
  warnings: readonly string[];
  survey: ChoicesSurvey | null;
}

function contextOf(cached: ListedChoices | null): ChoicesContext {
  return { warnings: cached?.warnings ?? [], survey: cached?.survey ?? null };
}

/** One provider's options for the collection: a draft, saved as a whole. */
export const ProviderSection: React.FC<{
  scope: string;
  collection: string;
  providerId: string;
  declared: AssetRequestOptions;
  stored: ProviderOptionValues;
  /** What the choices job answered last time, from the provider store's document. */
  cached: ListedChoices | null;
  deps: (onStage: (s: string) => void) => CollectionRequestDeps;
  onSaved: () => void;
  /** The choices jobs this panel follows; the app's own unless a test passes others. */
  jobs?: ChoicesJobs;
}> = ({ scope, collection, providerId, declared, stored, cached, deps, onSaved, jobs = choicesJobs }) => {
  const providerName = useProviderName()(providerId);
  const [draft, setDraft] = useState<Record<string, unknown>>({ ...stored });
  const [choices, setChoices] = useState<Readonly<Record<string, readonly OptionChoice[]>> | null>(cached?.options ?? null);
  const [listedAt, setListedAt] = useState<string | null>(cached?.listed_at ?? null);
  const [context, setContext] = useState<ChoicesContext>(contextOf(cached));
  useEffect(() => {
    setChoices(cached?.options ?? null);
    setListedAt(cached?.listed_at ?? null);
    setContext(contextOf(cached));
  }, [cached]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => setDraft({ ...stored }), [stored]);

  // The choices job for this collection and provider lives in `jobs`, not here: it outlives the
  // panel, and opening the panel again attaches to it rather than starting another.
  const key = choicesKey(collection, providerId);
  const run = useSyncExternalStore(
    jobs.subscribe,
    () => jobs.get(key),
    () => jobs.get(key),
  );
  const running = run?.phase === "running";
  const jobDeps = () => deps(() => undefined);
  // Opening the panel resumes waiting for a job that outlasted the last wait, or one started
  // before a reload: its answer is picked up when it finishes.
  useEffect(() => {
    if (declared.choices) void jobs.resume(jobDeps(), collection, providerId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, jobs, declared.choices]);
  // A job that answers while the panel is open: show it now, and re-read the saved document.
  const seen = useRef(run);
  useEffect(() => {
    if (run === seen.current) return;
    seen.current = run;
    if (run?.phase !== "done") return;
    setChoices(run.answer.options);
    setListedAt(run.at);
    setContext({ warnings: run.answer.warnings, survey: run.answer.survey });
    if (!run.saveError) onSaved();
  }, [run, onSaved]);

  const dirty = JSON.stringify(draft) !== JSON.stringify(stored);
  const set = (name: string, value: unknown) => {
    setSaved(false);
    setDraft((d) => ({ ...d, [name]: value }));
  };

  const listChoices = (refresh: boolean) => {
    if (!declared.choices) return;
    void jobs.start(jobDeps(), scope, collection, providerId, declared.choices, refresh ? (declared.refresh ?? DEFAULT_CHOICES_REFRESH).options : null);
  };
  const checkAgain = () => void jobs.resume(jobDeps(), collection, providerId);
  const refreshDecl = declared.refresh ?? DEFAULT_CHOICES_REFRESH;
  const survey = surveyLine(context.survey);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      // Only what the provider declares now: anything else would arrive as an option it does
      // not know.
      const values = Object.fromEntries(declared.decls.map((d) => [d.name, draft[d.name]]));
      await saveProviderOptions(collection, providerId, values);
      setSaved(true);
      onSaved();
    } catch (e) {
      setError(`Could not save: ${message(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const field = (decl: PluginJobOption): React.ReactNode => {
    const value = draft[decl.name];
    if (decl.type === "string_list") {
      const list = asList(value);
      const offered = choices?.[decl.name];
      if (offered) {
        // Stored values the provider no longer offers stay visible, so unticking them is possible.
        const extra: OptionChoice[] = list
          .filter((v) => !offered.some((c) => c.value === v))
          .map((v) => ({ value: v, label: v, description: "not offered now" }));
        return (
          <ul className="space-y-0.5 max-h-48 overflow-auto">
            {offered.length === 0 && extra.length === 0 && <li className="text-gray-500">The provider offers none for {collection.toUpperCase()}.</li>}
            {[...offered, ...extra].map((c) => (
              <li key={c.value}>
                <label className="flex items-start gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-blue-400"
                    checked={list.includes(c.value)}
                    onChange={(e) => set(decl.name, e.target.checked ? [...list, c.value] : list.filter((v) => v !== c.value))}
                  />
                  <span className="min-w-0">
                    <span className="text-gray-100 break-all">{c.label}</span>
                    {c.description && <span className="block text-gray-400 break-words">{c.description}</span>}
                    {c.unread && !c.description?.includes(c.unread) && (
                      <span className="block text-amber-300 break-words">Could not be read: {c.unread}</span>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        );
      }
      return (
        <textarea
          aria-label={decl.title ?? decl.name}
          rows={Math.min(6, Math.max(2, list.length + 1))}
          placeholder={decl.placeholder ? `${decl.placeholder} — one per line` : "one per line"}
          className="w-full px-1.5 py-0.5 rounded-sm bg-gray-800 border border-gray-600 text-gray-100 font-mono text-[11px]"
          value={list.join("\n")}
          onChange={(e) => set(decl.name, e.target.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean))}
        />
      );
    }
    if (decl.type === "bool") {
      return (
        <input
          type="checkbox"
          className="accent-blue-400"
          checked={value === undefined ? decl.default === true : value === true}
          onChange={(e) => set(decl.name, e.target.checked)}
        />
      );
    }
    if (decl.type === "enum") {
      return (
        <select
          className="px-1 py-0.5 rounded-sm bg-gray-800 border border-gray-600 text-gray-100"
          value={typeof value === "string" ? value : ""}
          onChange={(e) => set(decl.name, e.target.value || undefined)}
        >
          <option value="">(provider default)</option>
          {(decl.enum ?? []).map((v) => (
            <option key={v} value={v}>
              {decl.labels?.[v] ?? v}
            </option>
          ))}
        </select>
      );
    }
    const numeric = decl.type === "int" || decl.type === "float";
    return (
      <input
        type={numeric ? "number" : "text"}
        placeholder={decl.placeholder}
        className="w-full px-1.5 py-0.5 rounded-sm bg-gray-800 border border-gray-600 text-gray-100"
        value={value === undefined || value === null ? "" : String(value)}
        onChange={(e) => {
          const raw = e.target.value;
          if (!numeric) set(decl.name, raw);
          else set(decl.name, raw === "" ? undefined : decl.type === "int" ? parseInt(raw, 10) : parseFloat(raw));
        }}
      />
    );
  };

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5">
        <span className="font-medium text-gray-200 mr-auto" title={providerIdTitle(providerId)}>
            {providerName}
          </span>
        {declared.choices && (
          <button type="button" className={BTN} disabled={running} onClick={() => listChoices(false)} title={declared.choices.label}>
            {running ? "Listing…" : choices ? "List again" : "List choices"}
          </button>
        )}
        {declared.choices && (
          <button type="button" className={BTN} disabled={running} onClick={() => listChoices(true)} title={refreshDecl.description}>
            {refreshDecl.label}
          </button>
        )}
        <button type="button" className={BTN} disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? "Saving…" : "Save"}
        </button>
      </div>
      {declared.choices && <div className="text-gray-500">{refreshDecl.label}: {refreshDecl.description}</div>}
      {run?.phase === "running" && (
        <div className="text-gray-400">
          {run.stage ?? "asking the provider…"} The job keeps running if this panel is closed; its answer is saved when it
          finishes.
        </div>
      )}
      {run?.phase === "stalled" && (
        <div className="text-amber-300 break-words">
          {run.message}{" "}
          <button type="button" className={BTN} onClick={checkAgain}>
            Check again
          </button>
        </div>
      )}
      {run?.phase === "failed" && (
        <div className="text-red-300 break-words">
          Could not list the choices: {run.message}
          {run.warnings.length > 0 && (
            <ul className="list-disc pl-4">
              {run.warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {run?.phase === "done" && run.saveError && (
        <div className="text-amber-300 break-words">Listed, but the listing could not be saved for next time: {run.saveError}</div>
      )}
      {!running && listedAt && choices && (
        <div className="text-gray-500" title={listedAt}>
          Choices as listed {new Date(listedAt).toLocaleString()}. List again if the source has changed.
        </div>
      )}
      {choices && survey && <div className="text-gray-400">{survey}</div>}
      {choices && context.warnings.length > 0 && (
        <ul className="list-disc pl-4 text-amber-300 break-words">
          {context.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}
      {declared.decls.map((decl) => (
        <div key={decl.name} className="space-y-0.5">
          <div className="text-gray-300" title={decl.description}>
            {decl.title ?? decl.name}
          </div>
          {decl.description && <div className="text-gray-500">{decl.description}</div>}
          {field(decl)}
        </div>
      ))}
      {saved && !dirty && (
        <div className="text-emerald-300">Saved. Request the tree again for it to show what changed.</div>
      )}
      {error && <div className="text-red-300 break-words">{error}</div>}
    </div>
  );
};

const ProviderOptionsPanel: React.FC<{
  scope: string;
  collection: string;
  /** The providers that declare request options for this collection. */
  providers: ReadonlyMap<string, AssetRequestOptions>;
  deps: (onStage: (s: string) => void) => CollectionRequestDeps;
}> = ({ scope, collection, providers, deps }) => {
  const isAdmin = useMeStore((s) => s.isAdmin);
  const [doc, setDoc] = useState<ProviderOptionsDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    setError(null);
    readProviderOptions(collection)
      .then((read) => live && setDoc(read))
      .catch((e) => live && setError(`Could not read the provider options: ${message(e)}`));
    return () => {
      live = false;
    };
  }, [collection, version]);

  // Provider options live once, in the provider store, and are an admin's to set.
  if (!isAdmin) return null;

  return (
    <div className="px-1 py-1 space-y-2 border-b border-gray-700 text-xs">
      <div className="text-gray-400">
        Sent with every request for {collection.toUpperCase()} — its tree and every node's geometry — for every scope that reads it.
      </div>
      {providers.size === 0 && <div className="text-gray-500">No provider declares options for this collection.</div>}
      {error && <div className="text-red-300 break-words">{error}</div>}
      {doc &&
        [...providers.entries()]
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([providerId, declared]) => (
            <ProviderSection
              key={providerId}
              scope={scope}
              collection={collection}
              providerId={providerId}
              declared={declared}
              stored={doc.providers[providerId] ?? NOTHING_SET}
              cached={doc.choices?.[providerId] ?? null}
              deps={deps}
              onSaved={() => setVersion((v) => v + 1)}
            />
          ))}
    </div>
  );
};

export default ProviderOptionsPanel;
