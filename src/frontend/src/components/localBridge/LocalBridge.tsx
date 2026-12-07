// The local bridge in the viewer: its status indicator (with the connected computers, their
// actions, pairing by code, and how to turn it on), and "Open in Abaqus CAE..." for a partition run.
// The bridge is `ada client start` on the user's computer (ada.comms.local_bridge); the logic these
// render is services/localBridge/logic.ts.

import React, { useEffect, useRef, useState } from "react";

import { runtime } from "@/runtime/config";
import { localBridgeApi, type BridgeClient, type BridgeRequest } from "@/services/api/localBridge";
import {
  actionEnablement,
  bridgeCommand,
  bridgeState,
  CAE_OPEN_PARTITION,
  caeParams,
  eventLines,
  findAction,
  lastFraction,
  statusText,
  studioUrl,
  type CaeMode,
} from "@/services/localBridge/logic";
import { useLocalBridgePolling, useLocalBridgeStore } from "@/state/localBridgeStore";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

function thisStudio(): string {
  return studioUrl(typeof window !== "undefined" ? window.location.href : "http://localhost/", runtime.apiBase());
}

function copy(text: string): void {
  void navigator.clipboard?.writeText(text).catch(() => undefined);
}

export function CopyText({ text, testId }: { text: string; testId?: string }) {
  const [done, setDone] = useState(false);
  return (
    <span className="inline-flex items-center gap-1">
      <code className="px-1 py-0.5 rounded bg-gray-900 border border-gray-700 font-mono select-all break-all" data-testid={testId}>
        {text}
      </code>
      <button
        className={btn}
        title="Copy"
        onClick={() => {
          copy(text);
          setDone(true);
          window.setTimeout(() => setDone(false), 1500);
        }}
      >
        {done ? "Copied" : "Copy"}
      </button>
    </span>
  );
}

/** How to turn the bridge on: the exact command for this studio, with a copy button. */
export function LocalBridgePrompt({ studio }: { studio?: string }) {
  const cmd = bridgeCommand(studio ?? thisStudio());
  return (
    <div className="flex flex-col gap-1 text-xs" data-testid="local-bridge-prompt">
      <span className="text-gray-300">No local bridge is connected. Run this in a terminal on your computer (needs ada-py):</span>
      <CopyText text={cmd} testId="local-bridge-command" />
      <span className="text-gray-400">It lets this studio ask your computer to run installed tools; each request is approved in that terminal.</span>
    </div>
  );
}

function PairForm() {
  const [code, setCode] = useState("");
  const [note, setNote] = useState<string | null>(null);
  return (
    <form
      className="flex items-center gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        setNote(null);
        localBridgeApi
          .pair(code.trim())
          .then(() => {
            setNote("Paired: the bridge connects in a moment.");
            setCode("");
            void useLocalBridgeStore.getState().refresh();
          })
          .catch((err) => setNote(err instanceof Error ? err.message : String(err)));
      }}
    >
      <span className="text-gray-300">Pairing code from the terminal:</span>
      <input
        className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 w-24 font-mono uppercase"
        value={code}
        onChange={(e) => setCode(e.target.value)}
        placeholder="ABCD-EFGH"
        data-testid="local-bridge-pair-code"
      />
      <button className={btn} type="submit" disabled={!code.trim()}>
        Pair
      </button>
      {note ? <span className="text-gray-400">{note}</span> : null}
    </form>
  );
}

/** "Local bridge" status, with a panel: the connected computers and their actions, pairing, and
 *  the command to start one. */
export function LocalBridgeIndicator() {
  useLocalBridgePolling();
  const clients = useLocalBridgeStore((s) => s.clients);
  const error = useLocalBridgeStore((s) => s.error);
  const [open, setOpen] = useState(false);
  const state = bridgeState(clients, error);
  if (state === "unavailable") return null;
  const dot = state === "connected" ? "bg-green-400" : state === "none" ? "bg-gray-500" : "bg-yellow-400";
  const label = state === "connected" ? `connected (${clients!.map((c) => c.client.host || "computer").join(", ")})` : state === "none" ? "off" : "...";
  return (
    <span className="relative" data-testid="local-bridge">
      <button className={`${btn} flex items-center gap-1`} onClick={() => setOpen((v) => !v)} title="Run tools on your own computer through `ada client start`">
        <span className={`inline-block w-2 h-2 rounded-full ${dot}`} />
        Local bridge: {label}
      </button>
      {open ? (
        <div className="absolute z-50 mt-1 right-0 w-[32rem] max-w-[90vw] p-2 rounded border border-gray-600 bg-gray-800 shadow-lg flex flex-col gap-2 text-xs">
          {state === "connected" ? (
            clients!.map((c) => (
              <div key={c.client_id} className="flex flex-col gap-0.5">
                <span className="text-gray-200">
                  {c.client.host || "computer"} <span className="text-gray-400">{c.client.platform} · ada-py {c.client.adapy}</span>
                </span>
                {c.actions.length ? (
                  <ul className="list-disc ml-4" data-testid="local-bridge-actions">
                    {c.actions.map((a) => (
                      <li key={a.name} title={a.description}>
                        {a.title} <span className="text-gray-500">{a.name}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <span className="text-gray-400">No actions installed on it.</span>
                )}
              </div>
            ))
          ) : (
            <LocalBridgePrompt />
          )}
          <PairForm />
          {state === "connected" ? (
            <button className={`${btn} self-start`} onClick={() => void localBridgeApi.revoke().then(() => useLocalBridgeStore.getState().refresh())}>
              Disconnect and forget pairings
            </button>
          ) : null}
        </div>
      ) : null}
    </span>
  );
}

/** Follow one request to its end, long-polling its events. */
export function useBridgeRequest(requestId: string | null): BridgeRequest | null {
  const [req, setReq] = useState<BridgeRequest | null>(null);
  useEffect(() => {
    if (!requestId) return;
    let stop = false;
    let events: BridgeRequest["events"] = [];
    (async () => {
      let after = 0;
      while (!stop) {
        try {
          const r = await localBridgeApi.status(requestId, after, 20);
          events = events.concat(r.events);
          after = r.next;
          if (stop) return;
          setReq({ ...r, events });
          if (r.final) return;
        } catch {
          await new Promise((res) => setTimeout(res, 2000));
        }
      }
    })();
    return () => {
      stop = true;
    };
  }, [requestId]);
  return req;
}

/** The CAE dialog: mode and output folder, then the run's progress and result. */
export function OpenInCaeDialog({ runId, onClose }: { runId: string; onClose: () => void }) {
  const clients = useLocalBridgeStore((s) => s.clients);
  const [mode, setMode] = useState<CaeMode>("with_partitions");
  const [outputDir, setOutputDir] = useState("");
  const [requestId, setRequestId] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const req = useBridgeRequest(requestId);
  const offered = findAction(clients, CAE_OPEN_PARTITION);
  const fraction = req ? lastFraction(req.events) : null;
  const logRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [req?.events.length]);
  const submit = () => {
    setNote(null);
    localBridgeApi
      .run(offered?.action.name ?? CAE_OPEN_PARTITION, caeParams(runId, mode, outputDir), offered?.client.client_id)
      .then((r) => setRequestId(r.request_id))
      .catch((e) => setNote(e instanceof Error ? e.message : String(e)));
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50" data-testid="cae-dialog">
      <div className="w-[36rem] max-w-[95vw] p-3 rounded border border-gray-600 bg-gray-800 flex flex-col gap-2 text-xs">
        <div className="text-sm text-gray-100">Open in Abaqus CAE</div>
        <div className="text-gray-400">
          Run {runId}, on {offered?.client.client.host || "your computer"}. You approve it in the terminal running <code>ada client</code>.
        </div>
        <label className="flex items-center gap-2">
          What to open
          <select className="bg-gray-900 border border-gray-600 rounded px-1 py-0.5" value={mode} disabled={!!requestId} onChange={(e) => setMode(e.target.value as CaeMode)}>
            <option value="with_partitions">The input with the partitions</option>
            <option value="input_only">The input only</option>
          </select>
        </label>
        <label className="flex items-center gap-2">
          Output folder
          <input
            className="flex-1 bg-gray-900 border border-gray-600 rounded px-1 py-0.5 font-mono"
            value={outputDir}
            disabled={!!requestId}
            onChange={(e) => setOutputDir(e.target.value)}
            placeholder="(default: a folder in your temp dir)"
          />
        </label>
        {req ? (
          <div className="flex flex-col gap-1" data-testid="cae-progress">
            <span className={req.status === "done" ? "text-green-300" : req.final ? "text-red-300" : "text-gray-200"}>{statusText(req)}</span>
            {fraction !== null && !req.final ? (
              <div className="h-1.5 rounded bg-gray-700">
                <div className="h-1.5 rounded bg-cyan-500" style={{ width: `${Math.round(fraction * 100)}%` }} />
              </div>
            ) : null}
            <div ref={logRef} className="max-h-40 overflow-auto font-mono text-gray-300 bg-gray-900 rounded p-1">
              {eventLines(req.events).map((l, i) => (
                <div key={i}>{l}</div>
              ))}
            </div>
            {req.result?.output_path ? (
              <span className="flex items-center gap-1">
                Output: <CopyText text={String(req.result.output_path)} testId="cae-output-path" />
              </span>
            ) : null}
            {req.result?.message ? <span className="text-gray-300">{String(req.result.message)}</span> : null}
          </div>
        ) : null}
        {note ? <span className="text-red-300">{note}</span> : null}
        <div className="flex justify-end gap-2">
          {req && !req.final ? (
            <button className={btn} onClick={() => void localBridgeApi.cancel(req.request_id)}>
              Cancel
            </button>
          ) : null}
          {!requestId ? (
            <button className={btn} disabled={!offered} onClick={submit}>
              Open
            </button>
          ) : null}
          <button className={btn} onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}

/** "Open in Abaqus CAE..." for the open partition run: enabled only when a connected bridge offers
 *  the action; with no bridge, its tooltip and the indicator beside it say how to start one. */
export function OpenInCaeButton({ runId }: { runId: string | null }) {
  const clients = useLocalBridgeStore((s) => s.clients);
  const error = useLocalBridgeStore((s) => s.error);
  return <OpenInCaeButtonView runId={runId} clients={clients} error={error} />;
}

/** {@link OpenInCaeButton} for given bridge state. */
export function OpenInCaeButtonView({ runId, clients, error }: { runId: string | null; clients: BridgeClient[] | null; error: string | null }) {
  const [open, setOpen] = useState(false);
  const en = actionEnablement(clients, error, CAE_OPEN_PARTITION, runId ? null : "Open a partition run first");
  if (bridgeState(clients, error) === "unavailable") return null;
  return (
    <>
      <button
        className={btn}
        disabled={!en.enabled}
        title={en.reason ?? "Download this run and open it in Abaqus CAE on your computer"}
        onClick={() => setOpen(true)}
        data-testid="open-in-cae"
      >
        Open in Abaqus CAE…
      </button>
      {en.needsBridge ? (
        <span className="text-gray-400" data-testid="open-in-cae-hint">
          (start <code>ada client</code>: see Local bridge)
        </span>
      ) : null}
      {open && runId ? <OpenInCaeDialog runId={runId} onClose={() => setOpen(false)} /> : null}
    </>
  );
}
