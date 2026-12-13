// Starting a procedural model: ask for a name, create it in a scope's storage, open it in the
// builder. The storage browser's "+" menu and core's `core:builder-new` command both go through here.

import {alertDialog, errorText, promptDialog} from "@/plugins/dialogs";
import {newModelSeed} from "@/state/cellbuilder/builderDefaults";
import {viewerApi} from "@/services/viewerApi";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";

/**
 * Ask for a name, create the model in scope `scopeKey` (default: the active scope) and open it.
 * `beforeOpen` runs once it is created and before it opens (the storage list refreshes, so the
 * panel never shows the model as unsaved). Resolves false when the user cancelled or it failed.
 *
 * Before creating, asks the shell (`newModelSeed`, from `setBuilderDefaults`) for an
 * engine + doc to seed the model with. With none (no shell, no hook, or the hook declines),
 * the model is created and opened exactly as before -- the deployment's default engine, the
 * empty doc. With one, the model is created FOR that engine and the doc is committed before
 * opening, the same sequence "New model from template" uses
 * (`createProceduralModelFromTemplate`), so a seeded new model is indistinguishable from one
 * picked from the template menu.
 */
export async function createAndOpenProceduralModel(scopeKey?: string, beforeOpen?: () => Promise<void> | void): Promise<boolean> {
    const name = await promptDialog({
        title: "New procedural model",
        label: "Name for the new procedural model",
        confirmLabel: "Create",
    });
    if (!name || !name.trim()) return false;
    try {
        const key = scopeKey ?? scopeUrlPart(useScopeStore.getState().current);
        // Ensure the advertised engine list (carrying `supports_grouping`, `loft_profile`, etc.)
        // is already loaded before the newly created model opens, in parallel with creation so it
        // adds zero latency and never leaves engine-gated actions ("New structure") missing on the
        // first menu open.
        const store = useCellBuilderStore.getState();
        const enginesReady = store.engines.length === 0 ? store.fetchEngines().catch(() => undefined) : null;
        const seed = await newModelSeed();
        // No seed: created and opened exactly as before this feature existed -- no engine named,
        // so the deployment's default decides (CompileSettingsBody/deploymentDefaultEngine.test.ts
        // pins the exact, engine-less call for this path).
        if (!seed) {
            const detail = await viewerApi.createProceduralModel(key, name.trim());
            await beforeOpen?.();
            await enginesReady;
            useCellBuilderStore.getState().open(detail.id, detail.name, detail.revision, detail.doc);
            return true;
        }
        const detail = await viewerApi.createProceduralModel(key, name.trim(), {engine: seed.engine});
        const doc = seed.doc.engine ? seed.doc : {...seed.doc, engine: seed.engine};
        const {revision} = await viewerApi.commitProceduralModel(key, detail.id, doc, detail.revision);
        const fresh = await viewerApi.getProceduralModel(key, detail.id);
        await beforeOpen?.();
        await enginesReady;
        useCellBuilderStore.getState().open(fresh.id, fresh.name, revision, fresh.doc);
        return true;
    } catch (e) {
        void alertDialog({title: "Failed to create procedural model", body: errorText(e), tone: "danger"});
        return false;
    }
}
