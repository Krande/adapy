// The local bridge in the viewer: its status indicator (with the connected computers, their
// actions, pairing by code, and how to turn it on), and "Open in Abaqus CAE..." for a partition run.
// The bridge is `ada client start` on the user's computer (ada.comms.local_bridge); the logic these
// render is services/localBridge/logic.ts.

import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { listToastSlots, registerToastSlot, unregisterToastSlot } from "@/layout/toastSlots";
import { runtime } from "@/runtime/config";
import { localBridgeApi, type BridgeClient } from "@/services/api/localBridge";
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
import { isRunning, useBridgeTaskStore, type BridgeTask } from "@/state/bridgeTaskStore";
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

/** A task's title, in its dialog and its toast. */
export function taskTitle(t: BridgeTask): string {
  return `Abaqus CAE export: ${t.runId}`;
}

function ProgressBar({ fraction }: { fraction: number }) {
  return (
    <div className="h-1.5 rounded bg-gray-700">
      <div className="h-1.5 rounded bg-cyan-500" style={{ width: `${Math.round(fraction * 100)}%` }} />
    </div>
  );
}

export interface CaeDialogProps {
  task: BridgeTask;
  /** The connected bridge offering the action, if any. */
  offered: { client: BridgeClient; action: { name: string } } | null;
  onEdit: (patch: Partial<Pick<BridgeTask, "mode" | "outputDir">>) => void;
  onSubmit: () => void;
  onMinimise: () => void;
  onCancel: () => void;
  onClose: () => void;
}

/** The CAE dialog for a task: mode and output folder, then the run's progress, log and result. */
export function OpenInCaeDialogView({ task, offered, onEdit, onSubmit, onMinimise, onCancel, onClose }: CaeDialogProps) {
  const { req } = task;
  const sent = !!task.requestId || !!task.submitting;
  const fraction = req ? lastFraction(req.events) : null;
  const logRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [req?.events.length]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50" data-testid="cae-dialog">
      <div className="w-[36rem] max-w-[95vw] p-3 rounded border border-gray-600 bg-gray-800 flex flex-col gap-2 text-xs">
        <div className="flex items-center gap-2">
          <div className="flex-1 text-sm text-gray-100">Open in Abaqus CAE</div>
          {isRunning(task) ? (
            <button className={btn} onClick={onMinimise} title="Keep it running in the toasts" data-testid="cae-minimise">
              Minimise
            </button>
          ) : null}
        </div>
        <div className="text-gray-400">
          Run {task.runId}, on {task.host || offered?.client.client.host || "your computer"}. You approve it in the terminal running <code>ada client</code>.
        </div>
        <label className="flex items-center gap-2">
          What to open
          <select className="bg-gray-900 border border-gray-600 rounded px-1 py-0.5" value={task.mode} disabled={sent} onChange={(e) => onEdit({ mode: e.target.value as CaeMode })}>
            <option value="with_partitions">The input with the partitions</option>
            <option value="input_only">The input only</option>
          </select>
        </label>
        <label className="flex items-center gap-2">
          Output folder
          <input
            className="flex-1 bg-gray-900 border border-gray-600 rounded px-1 py-0.5 font-mono"
            value={task.outputDir}
            disabled={sent}
            onChange={(e) => onEdit({ outputDir: e.target.value })}
            placeholder="(default: a folder in your temp dir)"
          />
        </label>
        {req ? (
          <div className="flex flex-col gap-1" data-testid="cae-progress">
            <span className={req.status === "done" ? "text-green-300" : req.final ? "text-red-300" : "text-gray-200"}>{statusText(req)}</span>
            {fraction !== null && !req.final ? <ProgressBar fraction={fraction} /> : null}
            <div ref={logRef} className="max-h-40 overflow-auto font-mono text-gray-300 bg-gray-900 rounded p-1" data-testid="cae-log">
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
        {task.note ? <span className="text-red-300">{task.note}</span> : null}
        <div className="flex justify-end gap-2">
          {isRunning(task) ? (
            <button className={btn} disabled={!task.requestId} onClick={onCancel}>
              Cancel
            </button>
          ) : null}
          {!sent ? (
            <button className={btn} disabled={!offered} onClick={onSubmit}>
              Open
            </button>
          ) : null}
          <button className={btn} onClick={onClose} title={isRunning(task) ? "Keeps running in the toasts" : undefined}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}

export interface CaeToastProps {
  task: BridgeTask;
  onOpen: () => void;
  onCancel: () => void;
  onDismiss: () => void;
}

/** A minimised task in the toast stack: status and progress while it runs, the result once it ends. */
export function BridgeTaskToast({ task, onOpen, onCancel, onDismiss }: CaeToastProps) {
  const { req } = task;
  const running = isRunning(task);
  const fraction = req ? lastFraction(req.events) : null;
  const lines = req ? eventLines(req.events) : [];
  const status = req ? statusText(req) : "Sending";
  const tone = req?.status === "done" ? "text-green-300" : req?.final ? "text-red-400" : "text-gray-400";
  return (
    <div className="bg-gray-800 text-gray-100 rounded-sm shadow-lg px-3 py-2 text-xs border border-gray-700 flex flex-col gap-1" data-testid="cae-toast">
      <div className="flex items-center gap-2">
        <span className="truncate flex-1" title={taskTitle(task)}>
          {taskTitle(task)}
        </span>
        <span className={tone} data-testid="cae-toast-status">
          {status}
        </span>
      </div>
      {running && lines.length ? (
        <span className="truncate text-gray-300" title={lines[lines.length - 1]}>
          {lines[lines.length - 1]}
        </span>
      ) : null}
      {running && fraction !== null ? <ProgressBar fraction={fraction} /> : null}
      {!running && req?.result?.message ? <span className="text-gray-300 break-words">{String(req.result.message)}</span> : null}
      {!running && req?.result?.output_path ? <CopyText text={String(req.result.output_path)} testId="cae-toast-output-path" /> : null}
      {task.note ? <span className="text-red-400">{task.note}</span> : null}
      <div className="flex justify-end gap-2">
        <button className={btn} onClick={onOpen} data-testid="cae-toast-open">
          Open
        </button>
        {running ? (
          <button className={btn} disabled={!task.requestId} onClick={onCancel} data-testid="cae-toast-cancel">
            Cancel
          </button>
        ) : (
          <button className={btn} onClick={onDismiss} data-testid="cae-toast-dismiss">
            Dismiss
          </button>
        )}
      </div>
    </div>
  );
}

/** The followed bridge tasks: a toast for each minimised one, and the dialog of the open one. */
export function BridgeTasks() {
  const tasks = useBridgeTaskStore((s) => s.tasks);
  const clients = useLocalBridgeStore((s) => s.clients);
  const s = useBridgeTaskStore.getState();
  const offered = findAction(clients, CAE_OPEN_PARTITION);
  const all = Object.values(tasks);
  const shown = all.find((t) => !t.minimised);
  return (
    <>
      {all
        .filter((t) => t.minimised && t.requestId)
        .map((t) => (
          <BridgeTaskToast key={t.id} task={t} onOpen={() => s.restore(t.id)} onCancel={() => void s.cancel(t.id)} onDismiss={() => s.dismiss(t.id)} />
        ))}
      {shown && typeof document !== "undefined"
        ? createPortal(
            <OpenInCaeDialogView
              task={shown}
              offered={offered}
              onEdit={(p) => s.edit(shown.id, p)}
              onSubmit={() => void s.submit(shown.id, offered?.action.name ?? CAE_OPEN_PARTITION, offered?.client.client_id, offered?.client.client.host ?? null)}
              onMinimise={() => s.minimise(shown.id)}
              onCancel={() => void s.cancel(shown.id)}
              onClose={() => s.close(shown.id)}
            />,
            document.body,
          )
        : null}
    </>
  );
}

/** While any bridge task is followed, it has a slot in the app's toast stack (which also hosts its
 *  dialog, so the dialog outlives the button that opened it). */
export const BRIDGE_TASK_SLOT = "local-bridge-tasks";
function syncSlot(tasks: Record<string, BridgeTask>): void {
  if (Object.keys(tasks).length) {
    if (!listToastSlots().some((x) => x.id === BRIDGE_TASK_SLOT)) registerToastSlot({ id: BRIDGE_TASK_SLOT, render: () => <BridgeTasks /> });
  } else unregisterToastSlot(BRIDGE_TASK_SLOT);
}
useBridgeTaskStore.subscribe((st) => syncSlot(st.tasks));

/** "Open in Abaqus CAE..." for the open partition run: enabled only when a connected bridge offers
 *  the action; with no bridge, its tooltip and the indicator beside it say how to start one. */
export function OpenInCaeButton({ runId }: { runId: string | null }) {
  const clients = useLocalBridgeStore((s) => s.clients);
  const error = useLocalBridgeStore((s) => s.error);
  return <OpenInCaeButtonView runId={runId} clients={clients} error={error} />;
}

/** {@link OpenInCaeButton} for given bridge state. */
export function OpenInCaeButtonView({ runId, clients, error }: { runId: string | null; clients: BridgeClient[] | null; error: string | null }) {
  const en = actionEnablement(clients, error, CAE_OPEN_PARTITION, runId ? null : "Open a partition run first");
  if (bridgeState(clients, error) === "unavailable") return null;
  return (
    <>
      <button
        className={btn}
        disabled={!en.enabled}
        title={en.reason ?? "Download this run and open it in Abaqus CAE on your computer"}
        onClick={() => runId && useBridgeTaskStore.getState().open(runId)}
        data-testid="open-in-cae"
      >
        Open in Abaqus CAE…
      </button>
      {en.needsBridge ? (
        <span className="text-gray-400" data-testid="open-in-cae-hint">
          (start <code>ada client</code>: see Local bridge)
        </span>
      ) : null}
    </>
  );
}

