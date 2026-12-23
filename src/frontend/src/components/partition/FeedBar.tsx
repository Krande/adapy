// The run feed in the partition mode (DEV ONLY; hidden when the viewer has no feed): a picker of
// the algorithm's finished runs, newest first, with coverage and time; a "new run" notice from
// polling the list every 15 s; and the diff against the run before (changed / new cells).
// A run in the scope's storage -- a selection opened in FEA Studio -- has its download here too, with
// or without a feed.

import React, { useEffect, useMemo, useRef, useState } from "react";

import { parsePartitionResult } from "@/assets/partitions";
import { ListboxSelect, type ListboxOption } from "@/components/common/ListboxSelect";
import { LocalBridgeIndicator, OpenInCaeButton } from "@/components/localBridge/LocalBridge";
import { DownloadInputButton } from "./DownloadInput";
import { FEED_POLL_MS, feedFile, feedJson, feedKey, fmtCoverage, listFeedRuns, newRuns, previousRun, storedRun, storedRunId, type FeedReport, type FeedRun } from "@/services/partitionFeed";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { indexTopo } from "@/topo/model";
import { ADJUSTED_TOPO_FILE, INPUT_TOPO_FILE } from "@/utils/partition/inputTopo";
import { loadPartitionTopology } from "@/utils/partition/load";
import { diffCounts, diffRuns, DIFF_COLORS } from "@/utils/partition/runDiff";
import { runScope, scopeBadge, scopeHover, type RunScope } from "@/utils/partition/runScope";
import { platesOf } from "@/topo/queries";

import { cellTechnique } from "@/utils/partition/cellColours";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

function when(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function runLabel(r: FeedRun): string {
  const cells = r.cells !== undefined ? ` · ${r.cells} cells${r.unmeshed ? ` (${r.unmeshed} unmeshed)` : ""}` : "";
  const failed = r.failed_stages ? ` · ${r.failed_stages} stage${r.failed_stages === 1 ? "" : "s"} failed` : "";
  return `${r.run_id} · ${when(r.finished_at)} · coverage ${fmtCoverage(r.coverage)}${cells}${failed}`;
}

/** A run as the picker's two-line row: the name, then time · coverage · cells (unmeshed), and a
 *  failed-stages badge. */
export function runRow(r: FeedRun): { name: string; meta: string; failed: string | null; subset: string | null; subsetHover: string } {
  const parts = [when(r.finished_at), `coverage ${fmtCoverage(r.coverage)}`];
  if (r.cells !== undefined) parts.push(`${r.cells} cells${r.unmeshed ? ` (${r.unmeshed} unmeshed)` : ""}`);
  const sc = runScope({ scope: r.scope });
  return {
    name: r.run_id,
    meta: parts.join(" · "),
    failed: r.failed_stages ? `${r.failed_stages} stage${r.failed_stages === 1 ? "" : "s"} failed` : null,
    subset: sc?.subset ? `${sc.n}${sc.of !== null ? `/${sc.of}` : ""} plates` : null,
    subsetHover: scopeHover(sc),
  };
}

/** The open run's scope: its report's, else the plates it built against the input bodies. */
export function useRunScope(): RunScope | null {
  const report = usePartitionStore((s) => s.feed?.report);
  const index = usePartitionStore((s) => s.baseIndex);
  const input = usePartitionStore((s) => s.inputTopo);
  return useMemo(
    () => runScope(report as { scope?: unknown; excludes?: unknown } | null | undefined, index ? { modelBodies: platesOf(index.model).length, inputBodies: input ? new Set(input.bodyOfCell.values()).size : null } : undefined),
    [report, index, input],
  );
}

/** "Subset: 8 of 54 plates" when the open run partitioned only some of the input. */
export function SubsetBadge() {
  const scope = useRunScope();
  const text = scopeBadge(scope);
  if (!text) return null;
  return (
    <span className="shrink-0 rounded border border-amber-500 bg-amber-900/60 px-1.5 text-[11px] text-amber-100" title={scopeHover(scope)} data-testid="subset-badge">
      {text}
    </span>
  );
}

/** The picker's option for a run. */
export function runOption(r: FeedRun): ListboxOption {
  const row = runRow(r);
  return {
    value: r.run_id,
    title: runLabel(r),
    label: row.name,
    row: (
      <div className="min-w-0">
        <div className="truncate font-semibold" title={row.name}>
          {row.name}
        </div>
        <div className="flex min-w-0 items-center gap-1 text-[11px] text-gray-400">
          <span className="min-w-0 truncate">{row.meta}</span>
          {row.subset ? <span className="shrink-0 rounded bg-amber-900/70 px-1 text-amber-100" title={row.subsetHover}>{row.subset}</span> : null}
          {row.failed ? <span className="shrink-0 rounded bg-red-900/70 px-1 text-red-200">{row.failed}</span> : null}
        </div>
      </div>
    ),
  };
}

/** Open a feed run in the partition mode. */
export async function openFeedRun(run: FeedRun): Promise<void> {
  // The mesh pane draws the elements of mesh.vol.bin; mesh.glb (surface triangles, no elements)
  // only when the run has no volume mesh.
  const hasVol = run.files.includes("mesh.vol.bin");
  const [partition, glb, report, input, adjusted, mesh, inputTopo, adjustedTopo, meshVol] = await Promise.all([
    feedFile(run.run_id, "partition.json"),
    feedFile(run.run_id, "topo.glb"),
    feedJson<FeedReport>(run.run_id, "report.json"),
    run.files.includes("input.glb") ? feedFile(run.run_id, "input.glb") : Promise.resolve(null),
    run.files.includes("input_adjusted.glb") ? feedFile(run.run_id, "input_adjusted.glb").catch(() => null) : Promise.resolve(null),
    !hasVol && run.files.includes("mesh.glb") ? feedFile(run.run_id, "mesh.glb") : Promise.resolve(null),
    // The input and adjusted bodies' face / edge / vertex ids, when the run has them (optional).
    run.files.includes(INPUT_TOPO_FILE) ? feedFile(run.run_id, INPUT_TOPO_FILE).catch(() => null) : Promise.resolve(null),
    run.files.includes(ADJUSTED_TOPO_FILE) ? feedFile(run.run_id, ADJUSTED_TOPO_FILE).catch(() => null) : Promise.resolve(null),
    hasVol ? feedFile(run.run_id, "mesh.vol.bin").catch(() => null) : Promise.resolve(null),
  ]);
  if (!glb) throw new Error(`run ${run.run_id} has no topo.glb`);
  usePartitionStore.getState().open({
    key: feedKey(run.run_id),
    partitionJson: partition ? new TextDecoder().decode(partition) : null,
    glb,
    inputGlb: input,
    adjustedGlb: adjusted,
    inputTopoGlb: inputTopo,
    adjustedTopoGlb: adjustedTopo,
    meshGlb: mesh,
    meshVol,
    // The run list's scope (its denominator may come from a whole run) over the report's own.
    feed: { runId: run.run_id, report: run.scope && report ? { ...report, scope: { ...((report as { scope?: object }).scope ?? {}), ...run.scope } } : report },
  });
}

/** Diff the open run against `prev` (located cell by cell) and colour by it. */
export async function diffAgainst(prev: FeedRun): Promise<void> {
  const s = usePartitionStore.getState();
  if (!s.index || !s.feed) return;
  const [partition, glb] = await Promise.all([feedFile(prev.run_id, "partition.json"), feedFile(prev.run_id, "topo.glb")]);
  if (!glb) throw new Error(`run ${prev.run_id} has no topo.glb`);
  const result = partition ? parsePartitionResult(JSON.parse(new TextDecoder().decode(partition))) : null;
  const old = indexTopo(loadPartitionTopology({ owner: feedKey(prev.run_id), result, glb }).model);
  const overrides = s.replay?.cells ?? new Map();
  const diff = diffRuns(old, s.index, (ix, c) => (ix === s.index ? cellTechnique(ix, overrides, c) : (ix.cell(c)?.attrs.technique as string | undefined)));
  s.setFeedDiff(diff, prev.run_id);
  s.setColourBy("diff");
}

/** The open partition as a run in the scope's storage (a selection opened in FEA Studio, or its
 *  mesh run), or null when it is a feed run or a file of the user's. */
function useStoredRun(): FeedRun | null {
  const runId = storedRunId(usePartitionStore((s) => s.key));
  const [run, setRun] = useState<FeedRun | null>(null);
  useEffect(() => {
    setRun(null);
    if (!runId) return;
    let live = true;
    void storedRun(scopeUrlPart(useScopeStore.getState().current), runId)
      .then((r) => live && setRun(r))
      .catch(() => undefined); // no button is the answer
    return () => {
      live = false;
    };
  }, [runId]);
  return run;
}

export default function FeedBar() {
  const stored = useStoredRun();
  const [runs, setRuns] = useState<FeedRun[] | null>(null);
  const [fresh, setFresh] = useState<FeedRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const feed = usePartitionStore((s) => s.feed);
  const total = usePartitionStore((s) => s.index?.model.cells.length ?? 0);
  const known = useRef<FeedRun[] | null>(null);

  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        const next = await listFeedRuns();
        if (stop) return;
        if (next === null) {
          setRuns(null);
          return; // no feed here: stop polling
        }
        const added = known.current ? newRuns(known.current, next) : [];
        known.current = next;
        setRuns(next);
        if (added.length) setFresh(added[0]);
      } catch (e) {
        if (!stop) setNote(e instanceof Error ? e.message : String(e));
      }
      if (!stop) timer = window.setTimeout(poll, FEED_POLL_MS);
    };
    let timer = window.setTimeout(poll, 0);
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, []);

  if (runs === null) {
    if (!stored) return null;
    return (
      <div className="flex items-center gap-2 px-2 py-1 border-b border-gray-700 text-xs bg-gray-800/60" data-testid="stored-run">
        <DownloadInputButton key={stored.run_id} run={stored} />
      </div>
    );
  }
  const act = (fn: () => Promise<void>) => async () => {
    setBusy(true);
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const current = feed ? runs.find((r) => r.run_id === feed.runId) : undefined;
  const prev = feed ? previousRun(runs, feed.runId) : null;
  const counts = feed?.diff ? diffCounts(feed.diff, total) : null;
  return (
    <div className="flex flex-wrap items-center gap-2 px-2 py-1 border-b border-gray-700 text-xs bg-gray-800/60" data-testid="partition-feed">
      <span className="text-gray-300">Run feed</span>
      <ListboxSelect
        className="w-full bg-gray-800 border border-gray-600 rounded px-1 py-0.5"
        options={runs.map(runOption)}
        value={feed?.runId ?? null}
        placeholder={runs.length ? `${runs.length} run${runs.length === 1 ? "" : "s"} — pick one` : "no finished runs yet"}
        disabled={busy || !runs.length}
        onChange={(id) => {
          const r = runs.find((x) => x.run_id === id);
          if (r) void act(() => openFeedRun(r))();
        }}
        testId="feed-runs"
      />
      <SubsetBadge />
      <button className={btn} disabled={busy || !runs.length} onClick={act(() => openFeedRun(runs[0]))} title="Open the newest run">
        Newest
      </button>
      <button className={btn} disabled={busy || !prev} onClick={act(() => diffAgainst(prev!))} title="Colour cells by what changed against the run before">
        Diff vs previous
      </button>
      <DownloadInputButton key={current ? "feed" : stored?.run_id} run={current ?? stored ?? undefined} />
      <OpenInCaeButton runId={feed?.runId ?? null} />
      <LocalBridgeIndicator />
      {counts && feed?.against ? (
        <span className="flex items-center gap-2" data-testid="feed-diff">
          vs {feed.against}:
          <span><span className="inline-block w-2.5 h-2.5 rounded-sm mr-1" style={{ background: DIFF_COLORS.new }} />{counts.new} new</span>
          <span><span className="inline-block w-2.5 h-2.5 rounded-sm mr-1" style={{ background: DIFF_COLORS.changed }} />{counts.changed} changed</span>
          <span className="text-gray-400">{counts.same} same</span>
        </span>
      ) : null}
      {current?.failed_stages ? <span className="text-red-300">{current.failed_stages} stage(s) failed</span> : null}
      {feed?.report?.stages?.length ? (
        <span className="text-gray-400" title={feed.report.stages.map((s) => `${s.stage ?? "?"}: ${s.ok === false ? "FAILED" : "ok"}${s.message ? ` -- ${s.message}` : ""}`).join("\n")}>
          {feed.report.stages.length} stages
        </span>
      ) : null}
      {fresh && fresh.run_id !== feed?.runId ? (
        <span className="ml-auto flex items-center gap-2 rounded bg-cyan-900/80 border border-cyan-500 px-2 py-0.5" role="status" data-testid="feed-new-run">
          New run {fresh.run_id} ({fmtCoverage(fresh.coverage)})
          <button className={btn} onClick={act(() => openFeedRun(fresh).then(() => setFresh(null)))}>Open</button>
          <button className={btn} onClick={() => setFresh(null)}>Dismiss</button>
        </span>
      ) : null}
      {note ? <span className="text-red-300">{note}</span> : null}
    </div>
  );
}
