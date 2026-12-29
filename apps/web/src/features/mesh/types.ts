export type {
  Traffic,
  Workspace,
  WorkspaceLink,
  WorkspaceNode,
  WorkspaceSource,
} from "../../../../../contracts/foundation-client/types.gen";

/** The pages that one radio has below its own page. */
export const RADIO_TOOLS = {
  place: "Place on the map",
  requests: "Remote requests",
  routes: "Compare routes",
  connections: "Reported connections",
  key: "Public key",
  ids: "Previous IDs",
  details: "Details",
} as const;
export type RadioTool = keyof typeof RADIO_TOOLS;

export type Selection = {
  kind: "node" | "link" | "packet";
  id: string;
  /** Only a radio has such a page. */
  tool?: RadioTool;
} | null;
