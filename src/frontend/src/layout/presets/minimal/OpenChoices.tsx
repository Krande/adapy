// The Minimal preset's ways to open something, in order: a project (from the Sources tab's
// providers), a file in online storage (the Storage panel), a file on this computer. The first two
// need a server that lists scopes; without one only "This computer" is offered, and the preset
// keeps its single "Open a model" button.

import React from "react";

import {useScopeStore, scopeUrlPart} from "@/state/scopeStore";
import {localOpenEnv, type LocalOpenEnv} from "@/utils/scene/handlers/localOpenPlan";
import {LOCAL_SCENE_EXTS} from "@/utils/scene/handlers/sourceExts";
import {SCOPE_KIND_LABEL} from "@/utils/scope/useScopeChoice";

import {runCommand} from "../../commands";
import {coreShortcutKeys} from "../../shortcuts";
import {CORE_COMMAND_IDS as C} from "../../coreCommandIds";
import {lastProject, openProject, useProjectsToChoose} from "./openProject";

/** Whether the server side of opening is offered: a server (REST mode) that lists scopes. */
export function useServerOpen(restMode: boolean): boolean {
  const scopes = useScopeStore((s) => s.available.length);
  return restMode && scopes > 0;
}

const ROW =
  "flex w-full items-center gap-3 rounded-md border border-white/10 px-3 text-left text-[#e5e7eb] hover:bg-white/10 " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400";
const HINT = "text-xs text-[#9ca3af]";
const PRIMARY =
  "flex w-full items-center justify-center rounded-md bg-[#2563eb] px-3 text-sm font-semibold text-white hover:bg-[#1d4ed8] " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-300";

/** Past this many projects the list gets a filter box. */
export const PROJECT_FILTER_FROM = 8;

/**
 * What "This computer" runs here, and how its line says it. With a server that converts, the
 * open (Ctrl+O): GLB / glTF open in the browser, the formats the server converts are uploaded and
 * converted. With a server that does not convert, the upload, as the viewer's open button did
 * there. Without a server, the open: GLB / glTF.
 */
export function computerOpen(env: LocalOpenEnv = localOpenEnv()): {commandId: string; hint: string} {
  const others = env.uploadExts.filter((e) => !LOCAL_SCENE_EXTS.includes(e));
  const named = others.slice(0, 3).map((e) => e.replace(/^\./, "").toUpperCase());
  const formats = named.length ? `${named.join(", ")}${others.length > named.length ? " and more" : ""}` : "other formats";
  if (env.rest && env.convertEnabled) {
    return {commandId: C.openFile, hint: `GLB / glTF, or ${formats} (uploaded and converted); or drop a file anywhere`};
  }
  if (env.rest) return {commandId: C.uploadFile, hint: `Uploaded to online storage: GLB / glTF, ${formats}; or drop a file anywhere`};
  return {commandId: C.openFile, hint: "A GLB / glTF file, or drop a file anywhere"};
}

/** Projects are named in capitals, as the Sources tab's picker shows them. */
const shown = (collection: string) => collection.toUpperCase();

function Projects({phone, onChosen}: {phone: boolean; onChosen: () => void}) {
  const current = useScopeStore((s) => s.current);
  const scope = current ? scopeUrlPart(current) : null;
  const {projects, error, retry} = useProjectsToChoose(scope);
  const [filter, setFilter] = React.useState("");
  // On a phone the list unfolds under its row; with a mouse it is shown.
  const [unfolded, setUnfolded] = React.useState(!phone);
  const last = scope ? lastProject(scope) : null;
  const resume = last && projects?.includes(last) ? last : null;
  const choose = (c: string) => {
    void openProject(c);
    onChosen();
  };
  const tall = phone ? "min-h-14" : "min-h-9";
  return (
    <section className="flex flex-col gap-1.5" aria-label="Open a project" data-testid="minimal-open-projects">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-sm font-semibold">Open a project</span>
        {current && (
          <span className={`${HINT} min-w-0 truncate`} data-testid="minimal-open-scope" title={`Projects in ${current.name}`}>
            in {SCOPE_KIND_LABEL[current.kind] ?? current.kind}: {current.name}
          </span>
        )}
      </div>
      {resume && (
        <button type="button" className={`${PRIMARY} ${tall}`} data-testid="minimal-open-continue" onClick={() => choose(resume)}>
          <span className="truncate">Continue with {shown(resume)}</span>
        </button>
      )}
      {phone && (
        <button
          type="button"
          className={`${ROW} ${tall} text-sm`}
          aria-expanded={unfolded}
          data-testid="minimal-open-project-list"
          onClick={() => setUnfolded((u) => !u)}
        >
          <span className="flex-1">{resume ? "Another project" : "Choose a project"}</span>
          <span aria-hidden="true">{unfolded ? "▴" : "▾"}</span>
        </button>
      )}
      {unfolded &&
        (error ? (
          <div className={`${HINT} flex items-center gap-2`} data-testid="minimal-open-projects-error" title={error}>
            <span className="min-w-0 flex-1">Projects could not be read for {current?.name ?? "this scope"}.</span>
            <button type="button" className={`${ROW} w-auto min-h-8 shrink-0 px-2 text-xs`} data-testid="minimal-open-projects-retry" onClick={retry}>
              Retry
            </button>
          </div>
        ) : !projects ? (
          <div className={HINT}>Reading projects…</div>
        ) : !projects.length ? (
          <div className={HINT}>No projects in this scope.</div>
        ) : (
          <>
            {projects.length > PROJECT_FILTER_FROM && (
              <input
                type="search"
                className={`w-full rounded-md border border-white/15 bg-[#0b1220] px-2 text-sm text-[#e5e7eb] placeholder:text-[#9ca3af] ${phone ? "min-h-11" : "min-h-8"}`}
                placeholder={`Filter ${projects.length} projects`}
                aria-label="Filter projects"
                data-testid="minimal-open-projects-filter"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            )}
            <ul className={`flex flex-col gap-1 overflow-y-auto overscroll-contain ${phone ? "max-h-64" : "max-h-56"}`} role="list">
              {projects.filter((c) => !filter.trim() || c.toLowerCase().includes(filter.trim().toLowerCase())).map((c) => (
                <li key={c}>
                  <button
                    type="button"
                    className={`${ROW} ${tall} text-sm ${c === resume ? "border-[#3b82f6]/60" : ""}`}
                    data-testid={`minimal-open-project-${c}`}
                    onClick={() => choose(c)}
                  >
                    <span className="min-w-0 flex-1 truncate">{shown(c)}</span>
                    {c === resume && <span className={HINT}>last opened</span>}
                  </button>
                </li>
              ))}
            </ul>
          </>
        ))}
    </section>
  );
}

/**
 * The three ways to open, for a server that lists scopes: a project, online storage, this
 * computer. `onChosen` runs after a choice (a sheet closes); `openStorage` shows the Storage panel.
 */
export function OpenChoices({phone, onChosen, openStorage}: {phone: boolean; onChosen: () => void; openStorage: () => void}) {
  const tall = phone ? "min-h-14" : "min-h-11";
  const computer = computerOpen();
  const keys = computer.commandId === C.openFile ? coreShortcutKeys(C.openFile) : undefined;
  return (
    <div className="flex w-full flex-col gap-3 text-left" data-testid="minimal-open-choices">
      <Projects phone={phone} onChosen={onChosen} />
      <button
        type="button"
        className={`${ROW} ${tall}`}
        data-testid="minimal-open-storage"
        onClick={() => {
          openStorage();
          onChosen();
        }}
      >
        <span className="flex flex-1 flex-col py-1">
          <span className="text-sm font-semibold">Online storage</span>
          <span className={HINT}>Pick a file stored on the server</span>
        </span>
      </button>
      <button
        type="button"
        className={`${ROW} ${tall}`}
        data-testid="minimal-open-computer"
        title={keys ? `Pick a file on this computer (${keys})` : "Pick a file on this computer"}
        onClick={() => {
          runCommand(computer.commandId);
          onChosen();
        }}
      >
        <span className="flex flex-1 flex-col py-1">
          <span className="text-sm font-semibold">This computer</span>
          <span className={HINT}>{computer.hint}</span>
        </span>
      </button>
    </div>
  );
}
