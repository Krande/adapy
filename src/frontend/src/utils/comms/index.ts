import type { Comms } from "./types";
import { RESTComms } from "./rest_comms";

export type {
  Comms,
  CommsConnectHandler,
  CommsMessageHandler,
  Unsubscribe,
} from "./types";

// Singleton comms instance: the REST transport. A static page with the model inlined has no
// server and never connects it (window.DEACTIVATE_WS).
export const comms: Comms = new RESTComms();
