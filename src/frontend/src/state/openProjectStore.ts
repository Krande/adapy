// Whether "Load project models" (`core:open-project`, `utils/scene/openProject`) is running: one at
// a time. Its own module so the command's state is read without importing the loader.

import {create} from "zustand";

export const useOpenProjectStore = create<{running: boolean}>(() => ({running: false}));
