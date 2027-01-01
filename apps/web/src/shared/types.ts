import type { Snapshot } from "../../../../contracts/foundation-client/types.gen";

export type {
  AuditEntry,
  CredentialView as Credential,
  Identity,
  IssuedCredential,
  Link as MeshLink,
  ListedNode as MeshNode,
  PluginView as Plugin,
  SessionView as Session,
  Snapshot,
  Source as MeshSource,
} from "../../../../contracts/foundation-client/types.gen";

export type SignOutReason = "logout" | "expired";
export type StreamMessage =
  | { type: "snapshot"; snapshot: Snapshot }
  | { type: "messages-changed" }
  | {
      type: "state";
      state: "connecting" | "connected" | "reconnecting" | "unavailable";
      detail: string;
    }
  | { type: "signed-out"; reason: SignOutReason };
