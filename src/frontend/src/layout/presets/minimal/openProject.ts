// Opening a project from the Minimal preset's open choices. Which projects there are and how one is
// loaded is core's own (`@/hooks/useProjectsToOpen`, `@/utils/scene/openProject`): the Sources tab's
// collections for the active scope, and the load "Load project models" runs. This adds what the
// choices need around it: whether the list is still being read or could not be, a retry, the project
// last opened, and the Sources tab brought up on the one chosen.

import React from "react";

import {useProjectsToOpen} from "@/hooks/useProjectsToOpen";
import {useAssetBrowserStore} from "@/state/assetBrowserStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import type {OpenProjectOutcome} from "@/utils/scene/openProject";

import {CORE_PANEL_IDS} from "../../corePanelIds";
import {revealPanel} from "../../reveal";

const LAST_KEY = (scope: string) => `ada.minimal.lastProject.${scope}`;

/** The project last opened from here in `scope`; null when none was (or storage cannot be read). */
export function lastProject(scope: string): string | null {
  try {
    return localStorage.getItem(LAST_KEY(scope));
  } catch {
    return null;
  }
}

function rememberProject(scope: string, collection: string): void {
  try {
    localStorage.setItem(LAST_KEY(scope), collection);
  } catch {
    // Storage unavailable: nothing to continue with next time.
  }
}

export interface ProjectsToChoose {
  /** The projects, sorted; null while they are being read (or when they could not be). */
  projects: readonly string[] | null;
  /** Why they could not be read, as the request said it (for a tooltip, not for the page). */
  error: string | null;
  /** Read them again. */
  retry: () => void;
}

/** A server without the asset routes answers 404 (`jsonOrThrow`'s words): it has no projects, which is not a failure. */
const noAssetRoutes = (error: string): boolean => / failed: 404\b/.test(error);

/** The projects of the active scope `scope` (its URL form), with the state of reading them. */
export function useProjectsToChoose(scope: string | null): ProjectsToChoose {
  const projects = useProjectsToOpen();
  const ours = useAssetBrowserStore((s) => s.scope === scope);
  const listed = useAssetBrowserStore((s) => s.collections !== null);
  const loading = useAssetBrowserStore((s) => s.indexLoading);
  const error = useAssetBrowserStore((s) => s.indexError);
  const retry = React.useCallback(() => {
    if (!scope) return;
    useAssetBrowserStore.getState().setIndexError(null);
    void import("@/utils/scene/openProject").then((m) => m.ensureProjectsLoaded(scope));
  }, [scope]);
  if (ours && listed) return {projects, error: null, retry};
  if (!ours || loading || error === null) return {projects: null, error: null, retry};
  return noAssetRoutes(error) ? {projects: [], error: null, retry} : {projects: null, error, retry};
}

/**
 * Open project `collection` of the active scope: the Sources tab comes up, and core's own project
 * load chooses the collection there and loads its models. A load that could not start says why in a
 * dialog, as the "Load project models" command does.
 */
export async function openProject(collection: string): Promise<OpenProjectOutcome> {
  rememberProject(scopeUrlPart(useScopeStore.getState().current), collection);
  revealPanel(CORE_PANEL_IDS.tree, {tab: "assets"});
  const {openProject: load} = await import("@/utils/scene/openProject");
  const out = await load(collection);
  if (out.kind === "refused") {
    const {alertDialog} = await import("@/plugins/dialogs");
    await alertDialog({title: "Load project models", body: out.reason});
  }
  return out;
}
