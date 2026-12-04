// Provider options: values a provider asks for that change WHAT its requests fetch, set once per
// collection and sent with every request for it -- the tree, and geometry for its nodes.
//
// WHO DECLARES WHAT. A provider's spec names, in `asset_request_options.options`, which of its own
// `job_options` are offered here; their types, titles and descriptions are those declarations.
// Optionally `asset_request_options.choices` is a request (`{options, collection_option}`) whose
// job answers what the options can be set to for one collection: `option_choices` on its summary,
// option name -> `[{value, label?, description?}]`. Core names no option and reads no value.
//
// WHY PER COLLECTION, NOT PER REQUEST. A collection is ONE published tree per provider. A tree
// requested with a value and geometry requested without it would not describe the same thing --
// the geometry request could not even find nodes the tree has. So the value belongs to the
// collection, and every request for it sends the same one.
//
// THE DOCUMENT is one blob per collection, `assets/_options/<collection>.json`, beside the saved
// view and the tree sets, shared by everyone in the scope.
//
// Pure: runs under `node --test`.

export const PROVIDER_OPTIONS_SCHEMA = "ada.assets/provider-options@1";

/** Lower case, whoever asks: the Sources tab names a collection by its key (lower case by
 *  construction) and the request panel by the provider's own spelling ("ABC"). Taken as written,
 *  the panel saved to one blob and every tree request read another -- and found nothing, so the
 *  options were silently not sent. */
export function providerOptionsKey(collection: string): string {
  return `assets/_options/${collection.toLowerCase()}.json`;
}

export type ProviderOptionValues = Readonly<Record<string, unknown>>;

export interface ProviderOptionsDoc {
  readonly schema: typeof PROVIDER_OPTIONS_SCHEMA;
  /** provider id -> option name -> value. */
  readonly providers: Readonly<Record<string, ProviderOptionValues>>;
  /** provider id -> what its choices job last answered, and when. A CACHE: listing can mean
   *  starting a slow source system, and the answer rarely changes, so the panel shows this at
   *  once and "List again" refreshes it. Never what a request sends. */
  readonly choices?: Readonly<Record<string, ListedChoices>>;
  readonly updated_at?: string;
}

export interface ListedChoices {
  readonly listed_at: string;
  readonly options: Readonly<Record<string, readonly OptionChoice[]>>;
  /** What the job said alongside its answer (`warnings`), shown with the cached list. */
  readonly warnings?: readonly string[];
  /** The provider's word on how current its inventory is, when it gave one. */
  readonly survey?: ChoicesSurvey;
}

/** How current a provider's answer is. A provider that lists from an inventory of its source (a
 *  design-database provider, say, whose full survey of a large project takes minutes) answers at once
 *  from what it surveyed last, and says when that was:
 *  `sites_surveyed` (bool), `inventory_surveyed_at` (ISO time) and `inventory_fresh` (bool). */
export interface ChoicesSurvey {
  readonly surveyed: boolean;
  readonly at?: string;
  readonly fresh?: boolean;
}

export const EMPTY_PROVIDER_OPTIONS: ProviderOptionsDoc = { schema: PROVIDER_OPTIONS_SCHEMA, providers: {} };

export class ProviderOptionsDocError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ProviderOptionsDocError";
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === "object" && !Array.isArray(v);
}

/** Parse the stored document. Empty reads as nothing set; an UNKNOWN SCHEMA THROWS, because the
 *  values decide what every request fetches and a viewer must not write over what it cannot read. */
export function parseProviderOptionsDoc(raw: unknown): ProviderOptionsDoc {
  let value: unknown = raw;
  if (typeof raw === "string") {
    if (!raw.trim()) return EMPTY_PROVIDER_OPTIONS;
    try {
      value = JSON.parse(raw);
    } catch {
      throw new ProviderOptionsDocError("the provider options document is not JSON");
    }
  }
  if (value === null || value === undefined) return EMPTY_PROVIDER_OPTIONS;
  if (!isRecord(value)) throw new ProviderOptionsDocError("the provider options document is not a JSON object");
  if (value.schema !== PROVIDER_OPTIONS_SCHEMA) {
    throw new ProviderOptionsDocError(
      `the provider options document is ${JSON.stringify(value.schema)}; this viewer reads ` +
        `${PROVIDER_OPTIONS_SCHEMA} only, and will not write over a document it cannot fully read`,
    );
  }
  const providers: Record<string, ProviderOptionValues> = {};
  if (isRecord(value.providers)) {
    for (const [id, values] of Object.entries(value.providers)) {
      if (id && isRecord(values)) providers[id] = { ...values };
    }
  }
  const choices: Record<string, ListedChoices> = {};
  if (isRecord(value.choices)) {
    for (const [id, listed] of Object.entries(value.choices)) {
      if (!id || !isRecord(listed) || typeof listed.listed_at !== "string") continue;
      // The same reading as a job's summary: malformed entries dropped, not guessed at.
      const warnings = stringList(listed.warnings);
      const survey = isRecord(listed.survey) ? surveyOf({
        sites_surveyed: listed.survey.surveyed,
        inventory_surveyed_at: listed.survey.at,
        inventory_fresh: listed.survey.fresh,
      }) : null;
      choices[id] = {
        listed_at: listed.listed_at,
        options: parseOptionChoices({ option_choices: listed.options }),
        ...(warnings.length ? { warnings } : {}),
        ...(survey ? { survey } : {}),
      };
    }
  }
  return {
    schema: PROVIDER_OPTIONS_SCHEMA,
    providers,
    ...(Object.keys(choices).length ? { choices } : {}),
    ...(typeof value.updated_at === "string" ? { updated_at: value.updated_at } : {}),
  };
}

/** `doc` with one provider's listed choices replaced; values and other providers kept. */
export function withListedChoices(
  doc: ProviderOptionsDoc,
  providerId: string,
  options: Readonly<Record<string, readonly OptionChoice[]>>,
  at: string,
  context: { warnings?: readonly string[]; survey?: ChoicesSurvey | null } = {},
): ProviderOptionsDoc {
  const listed: ListedChoices = {
    listed_at: at,
    options,
    ...(context.warnings?.length ? { warnings: [...context.warnings] } : {}),
    ...(context.survey ? { survey: context.survey } : {}),
  };
  return { ...doc, choices: { ...(doc.choices ?? {}), [providerId]: listed } };
}

export function serialiseProviderOptionsDoc(doc: ProviderOptionsDoc): string {
  return JSON.stringify(doc);
}

/** Is `v` a value worth sending? An empty list or string is the same as not set. */
function isSet(v: unknown): boolean {
  if (v === undefined || v === null) return false;
  if (typeof v === "string") return v.trim().length > 0;
  if (Array.isArray(v)) return v.length > 0;
  return true;
}

/** `doc` with one provider's values replaced -- unset ones dropped, and the provider removed when
 *  nothing is left. Every other provider's values are kept as stored. */
export function withProviderValues(doc: ProviderOptionsDoc, providerId: string, values: ProviderOptionValues, at: string): ProviderOptionsDoc {
  const kept = Object.fromEntries(Object.entries(values).filter(([, v]) => isSet(v)));
  const providers = { ...doc.providers };
  if (Object.keys(kept).length) providers[providerId] = kept;
  else delete providers[providerId];
  return { ...doc, schema: PROVIDER_OPTIONS_SCHEMA, providers, updated_at: at };
}

/** What a request for `providerId` sends: its stored values for the options it declares now, set
 *  ones only. A value for an option the provider stopped declaring is not sent -- it would arrive
 *  as an option the provider does not know. */
export function requestValues(doc: ProviderOptionsDoc, providerId: string, declared: readonly string[]): Record<string, unknown> {
  const stored = doc.providers[providerId] ?? {};
  const out: Record<string, unknown> = {};
  for (const name of declared) if (isSet(stored[name])) out[name] = stored[name];
  return out;
}

/** One value an option can take, as the provider's choices job describes it. */
export interface OptionChoice {
  readonly value: string;
  readonly label: string;
  readonly description?: string;
  /** Why the provider could not read this one (`unread`), when it says so on the choice itself.
   *  A provider may instead put the reason in `description`; either is shown. */
  readonly unread?: string;
}

/** `option_choices` off a choices job's summary: option name -> its choices. Anything malformed
 *  is dropped; a summary without it is no choices at all. */
export function parseOptionChoices(summary: unknown): Record<string, OptionChoice[]> {
  const out: Record<string, OptionChoice[]> = {};
  const raw = isRecord(summary) ? summary.option_choices : undefined;
  if (!isRecord(raw)) return out;
  for (const [name, list] of Object.entries(raw)) {
    if (!Array.isArray(list)) continue;
    const seen = new Set<string>();
    const choices: OptionChoice[] = [];
    for (const c of list) {
      const value = isRecord(c) && typeof c.value === "string" ? c.value : typeof c === "string" ? c : "";
      if (!value || seen.has(value)) continue;
      seen.add(value);
      const label = isRecord(c) && typeof c.label === "string" && c.label ? c.label : value;
      const description = isRecord(c) && typeof c.description === "string" && c.description ? c.description : undefined;
      const unread = isRecord(c) && typeof c.unread === "string" && c.unread.trim() ? c.unread.trim() : undefined;
      choices.push({ value, label, ...(description ? { description } : {}), ...(unread ? { unread } : {}) });
    }
    out[name] = choices;
  }
  return out;
}

function stringList(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((s): s is string => typeof s === "string" && s.trim().length > 0) : [];
}

function surveyOf(s: Record<string, unknown>): ChoicesSurvey | null {
  if (typeof s.sites_surveyed !== "boolean") return null;
  const at = typeof s.inventory_surveyed_at === "string" && s.inventory_surveyed_at.trim() ? s.inventory_surveyed_at : undefined;
  return {
    surveyed: s.sites_surveyed,
    ...(at ? { at } : {}),
    ...(typeof s.inventory_fresh === "boolean" ? { fresh: s.inventory_fresh } : {}),
  };
}

/** Everything the panel reads off a choices job's summary.
 *
 *  `options` is null when the summary carries NO answer -- missing, unreadable, or without an
 *  `option_choices` naming at least one option. That is not "the provider offers nothing": a job
 *  that ran out of time or failed half way leaves such a summary, and saving it as the listing
 *  would wipe the last good one. An option listed with no choices (`{dbs: []}`) IS an answer. */
export interface ChoicesAnswer {
  readonly options: Record<string, OptionChoice[]> | null;
  readonly warnings: string[];
  readonly survey: ChoicesSurvey | null;
}

export function readChoicesSummary(summary: unknown): ChoicesAnswer {
  if (!isRecord(summary)) return { options: null, warnings: [], survey: null };
  const options = parseOptionChoices(summary);
  return {
    options: Object.keys(options).length ? options : null,
    warnings: stringList(summary.warnings),
    survey: surveyOf(summary),
  };
}

/** "sites surveyed at <time>", "… (may be out of date)", or "sites not surveyed yet". */
export function surveyLine(survey: ChoicesSurvey | null | undefined, formatTime: (iso: string) => string = (iso) => new Date(iso).toLocaleString()): string | null {
  if (!survey) return null;
  if (!survey.surveyed) return "Sites not surveyed yet.";
  const when = survey.at ? ` at ${formatTime(survey.at)}` : "";
  return `Sites surveyed${when}${survey.fresh === false ? " (may be out of date — survey again to refresh)" : ""}.`;
}
