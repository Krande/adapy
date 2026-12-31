// What this page is, from its address: the viewer, or one of the canvas-less pages core's root
// (`AppRoot` in `@/app`) draws instead.

import {isPopoutPage} from "@/layout/popout";
import {runtime} from "@/runtime/config";
import {followerParams} from "@/utils/simChannel";

export type PageKind = "viewer" | "auth-callback" | "convert" | "admin" | "popout" | "sim-follower";

export function pageKind(): PageKind {
  if (runtime.isRestMode()) {
    const path = window.location.pathname;
    if (path === "/auth/callback") return "auth-callback";
    if (path.startsWith("/convert")) return "convert";
    if (path.startsWith("/admin")) return "admin";
  }
  if (isPopoutPage()) return "popout";
  // A canvas-less Simulation follower window (`?simfollow=…`).
  return followerParams() ? "sim-follower" : "viewer";
}
