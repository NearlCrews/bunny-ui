export type View = "Map" | "Topology";

export interface RendererState {
  phase: "loading" | "ready" | "failed";
  webgl2: boolean;
  message: string;
  renderedRevision: number;
  visibleLinkCount: number;
}

export interface Renderer {
  select(nodeId: string, showAllLinks: boolean): void;
  zoom(direction: 1 | -1): void;
  reset(): void;
  dispose(): void;
}

export type ReportState = (state: RendererState) => void;
export type SelectNode = (nodeId: string) => void;
