// Provider options: the per-collection document, what a request sends from it, and the choices a
// provider's job describes.

import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  EMPTY_PROVIDER_OPTIONS,
  PROVIDER_OPTIONS_SCHEMA,
  parseOptionChoices,
  parseProviderOptionsDoc,
  providerOptionsKey,
  readChoicesSummary,
  requestValues,
  serialiseProviderOptionsDoc,
  surveyLine,
  withListedChoices,
  withProviderValues,
} from "../../assets/providerOptions";

test("the document lives beside the view and the sets, one per collection", () => {
  assert.equal(providerOptionsKey("abc"), "assets/_options/abc.json");
});

test("the provider's spelling of a collection finds the same document as the tab's key", () => {
  // The request panel names a collection as the provider advertises it, the Sources tab by its
  // lower-case key; a tree request has to read what the Options panel saved.
  assert.equal(providerOptionsKey("ABC"), providerOptionsKey("abc"));
});

test("empty reads as nothing set; an unknown schema refuses rather than being overwritten", () => {
  assert.deepEqual(parseProviderOptionsDoc(""), EMPTY_PROVIDER_OPTIONS);
  assert.deepEqual(parseProviderOptionsDoc(null), EMPTY_PROVIDER_OPTIONS);
  assert.throws(() => parseProviderOptionsDoc("{"), /not JSON/);
  assert.throws(() => parseProviderOptionsDoc({ schema: "ada.assets/provider-options@2" }), /will not write over/);
});

test("malformed providers are dropped; values are kept as stored", () => {
  const doc = parseProviderOptionsDoc({
    schema: PROVIDER_OPTIONS_SCHEMA,
    providers: { p1: { dbs: ["A"], flag: true }, p2: "nope", "": { x: 1 } },
  });
  assert.deepEqual(doc.providers, { p1: { dbs: ["A"], flag: true } });
  assert.deepEqual(parseProviderOptionsDoc(serialiseProviderOptionsDoc(doc)).providers, doc.providers);
});

test("saving one provider keeps the others, drops unset values, and removes an emptied provider", () => {
  let doc = withProviderValues(EMPTY_PROVIDER_OPTIONS, "p1", { dbs: ["A"], name: "" }, "t1");
  doc = withProviderValues(doc, "p2", { dbs: ["B"] }, "t2");
  assert.deepEqual(doc.providers, { p1: { dbs: ["A"] }, p2: { dbs: ["B"] } });
  assert.equal(doc.updated_at, "t2");
  doc = withProviderValues(doc, "p1", { dbs: [] }, "t3");
  assert.deepEqual(doc.providers, { p2: { dbs: ["B"] } });
});

test("a request sends the provider's set values for the options it declares, nothing else", () => {
  const doc = parseProviderOptionsDoc({
    schema: PROVIDER_OPTIONS_SCHEMA,
    providers: { p1: { dbs: ["A"], gone: "x", off: false, empty: [] } },
  });
  assert.deepEqual(requestValues(doc, "p1", ["dbs", "off", "empty"]), { dbs: ["A"], off: false });
  assert.deepEqual(requestValues(doc, "other", ["dbs"]), {});
});

test("listed choices are kept as a cache beside the values, and survive a save of the values", () => {
  let doc = withProviderValues(EMPTY_PROVIDER_OPTIONS, "p1", { dbs: ["A"] }, "t1");
  doc = withListedChoices(doc, "p1", { dbs: [{ value: "A", label: "A", description: "2 sites" }] }, "t2");
  doc = withProviderValues(doc, "p1", { dbs: ["A", "B"] }, "t3");
  const back = parseProviderOptionsDoc(serialiseProviderOptionsDoc(doc));
  assert.deepEqual(back.providers, { p1: { dbs: ["A", "B"] } });
  assert.deepEqual(back.choices, { p1: { listed_at: "t2", options: { dbs: [{ value: "A", label: "A", description: "2 sites" }] } } });
  // The cache is never what a request sends.
  assert.deepEqual(requestValues(back, "p1", ["dbs", "choices"]), { dbs: ["A", "B"] });
});

test("a malformed cache entry is dropped, not guessed at", () => {
  const doc = parseProviderOptionsDoc({
    schema: PROVIDER_OPTIONS_SCHEMA,
    providers: {},
    choices: { p1: { options: { dbs: [{ value: "A" }] } }, p2: "nope", p3: { listed_at: "t", options: { dbs: [{ value: "B" }, 3] } } },
  });
  assert.deepEqual(doc.choices, { p3: { listed_at: "t", options: { dbs: [{ value: "B", label: "B" }] } } });
});

test("choices are read off the summary; malformed ones dropped, duplicates once", () => {
  assert.deepEqual(parseOptionChoices({}), {});
  assert.deepEqual(parseOptionChoices(null), {});
  assert.deepEqual(
    parseOptionChoices({
      option_choices: {
        dbs: [{ value: "A", label: "Alpha", description: "2 sites" }, { value: "A" }, "B", { label: "no value" }, 7],
        bad: "nope",
      },
    }),
    { dbs: [{ value: "A", label: "Alpha", description: "2 sites" }, { value: "B", label: "B" }] },
  );
});

test("a choices summary with no option_choices is NO answer, not an empty one", () => {
  for (const s of [undefined, null, "x", {}, { option_choices: {} }, { option_choices: "nope" }, { warnings: ["w"] }]) {
    assert.equal(readChoicesSummary(s).options, null, JSON.stringify(s));
  }
  assert.deepEqual(readChoicesSummary({ warnings: ["w", 3, ""] }).warnings, ["w"]);
  // An option listed with no choices is an answer.
  assert.deepEqual(readChoicesSummary({ option_choices: { dbs: [] } }).options, { dbs: [] });
});

test("a choices summary carries the provider's warnings and how current its inventory is", () => {
  const a = readChoicesSummary({
    option_choices: { dbs: [{ value: "A", unread: " locked " }] },
    sites_surveyed: true,
    inventory_surveyed_at: "2026-12-01T09:00:00Z",
    inventory_fresh: false,
    warnings: ["one database could not be read"],
  });
  assert.deepEqual(a.options, { dbs: [{ value: "A", label: "A", unread: "locked" }] });
  assert.deepEqual(a.warnings, ["one database could not be read"]);
  assert.deepEqual(a.survey, { surveyed: true, at: "2026-12-01T09:00:00Z", fresh: false });
  // A provider that says nothing about a survey gets no survey line.
  assert.equal(readChoicesSummary({ option_choices: { dbs: [] } }).survey, null);
});

test("the survey line", () => {
  const fmt = (iso: string) => `<${iso}>`;
  assert.equal(surveyLine(null), null);
  assert.equal(surveyLine({ surveyed: false }), "Sites not surveyed yet.");
  assert.equal(surveyLine({ surveyed: true, at: "T", fresh: true }, fmt), "Sites surveyed at <T>.");
  assert.match(surveyLine({ surveyed: true, at: "T", fresh: false }, fmt)!, /^Sites surveyed at <T> \(may be out of date/);
});

test("a listing's warnings and survey are kept in the document and read back", () => {
  const doc = withListedChoices(EMPTY_PROVIDER_OPTIONS, "vendor", { dbs: [{ value: "A", label: "A" }] }, "t1", {
    warnings: ["w1"],
    survey: { surveyed: true, at: "t0", fresh: true },
  });
  const back = parseProviderOptionsDoc(serialiseProviderOptionsDoc(doc));
  assert.deepEqual(back.choices?.vendor, {
    listed_at: "t1",
    options: { dbs: [{ value: "A", label: "A" }] },
    warnings: ["w1"],
    survey: { surveyed: true, at: "t0", fresh: true },
  });
  // Without context, nothing extra is written.
  const plain = withListedChoices(EMPTY_PROVIDER_OPTIONS, "vendor", {}, "t1");
  assert.deepEqual(plain.choices?.vendor, { listed_at: "t1", options: {} });
});