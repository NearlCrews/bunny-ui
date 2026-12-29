import type { Component } from "svelte";
import type { MeshState } from "../mesh-state.svelte";
import type { MeshView } from "../query";
import type { RadioTool, Workspace, WorkspaceNode } from "../types";

export interface RadioToolProps {
  mesh: MeshState;
  data: Workspace;
  node: WorkspaceNode;
  view: MeshView;
  onvisit: (href: string) => void;
  /** The connection is lost, so ages would grow without a reason. */
  frozen: boolean;
  canManage: boolean;
  canCommand: boolean;
  onrefresh: () => void;
  onexpired: () => void;
}

/** Each page under a radio loads when it opens. */
export const loadTool: Record<
  RadioTool,
  () => Promise<{ default: Component<RadioToolProps> }>
> = {
  place: () => import("./PlacePage.svelte"),
  requests: () => import("./RequestsPage.svelte"),
  routes: () => import("./TraceHistory.svelte"),
  connections: () => import("./ReportedConnections.svelte"),
  key: () => import("./KeyPage.svelte"),
  ids: () => import("./OtherIds.svelte"),
  details: () => import("./RadioDetails.svelte"),
};
