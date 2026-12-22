// Getting to FEM > Partition from wherever the user is. A UI without the mode (core's classic one has
// no modes) is left for the Desktop UI, in place: the scene, the selection and every store stay.

import { DESKTOP_UI_SHELL_ID } from "@/layout/desktop/desktopShell";
import { Mode, type ModeId } from "@/layout/modes";
import { activeShellMode, listShellModes, modeStore, setShellMode } from "@/layout/shellModes";
import { activeUiShellId, canSwitchInPlace, setActiveUiShell } from "@/plugins/uiShells";

/** How long the Desktop UI may take to be installed after the switch. */
const INSTALL_TIMEOUT_MS = 10_000;

const hasMode = (): boolean => listShellModes().some((m) => m.id === Mode.FemPartition);

/** Show FEM > Partition. Resolves, once it is on screen, with the way back to where the user was; an
 *  error when no UI here has the mode. */
export async function enterPartitionMode(): Promise<() => void> {
  const mode: ModeId | null = activeShellMode();
  if (setShellMode(Mode.FemPartition)) return () => void (mode && setShellMode(mode));

  const shell = activeUiShellId();
  // Never by a page reload: it would lose the selection being opened.
  if (!canSwitchInPlace(shell, DESKTOP_UI_SHELL_ID)) {
    throw new Error("This UI has no FEM > Partition mode. Switch to the Desktop UI and open the selection again.");
  }
  const installed = new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      stop();
      reject(new Error("The Desktop UI, which has the FEM > Partition mode, did not open."));
    }, INSTALL_TIMEOUT_MS);
    const stop = modeStore.subscribe(() => {
      if (!hasMode()) return;
      clearTimeout(timer);
      stop();
      resolve();
    });
  });
  setActiveUiShell(DESKTOP_UI_SHELL_ID, { reason: "fea-studio" });
  await installed;
  setShellMode(Mode.FemPartition);
  return () => setActiveUiShell(shell);
}
