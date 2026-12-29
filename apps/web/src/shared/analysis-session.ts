import type { PreviewView } from "./analysis-api";

/** A node, a link end, or a source with the name that the workspace shows. */
export interface NamedNode {
  id: string;
  name: string;
}

/** What the workspace shows at this moment. A question can take it as its scope. */
export interface WorkspaceView {
  filters: Record<string, string>;
  /** The name of the source filter, when one is set and known. */
  sourceName?: string | undefined;
  node: NamedNode | null;
  link: { transmitter: NamedNode; receiver: NamedNode } | null;
  /** The displayed range, or null while the view follows new observations. */
  range: { since: string; until: string } | null;
  paused: boolean;
}

/** One fixed scope. Later changes of the workspace do not change it. */
export interface QuestionScope {
  view: WorkspaceView;
  /** How many days before now it covers. The view's own range is 0. */
  days: number;
}

interface LinkEnds {
  id: string;
  transmitter: string;
  receiver: string;
  evidence: string;
}

/** What the workspace holds. The question page makes its view from it. */
export interface WorkspaceSource {
  filters: object;
  node: NamedNode | null;
  link: LinkEnds | null;
  /** The first radio that needs a look, and what is wrong with it. */
  look: (NamedNode & { text: string }) | null;
  /** Set only while the view does not follow new observations. */
  range: WorkspaceView["range"];
  paused: boolean;
  sources: readonly NamedNode[];
  nodes: ReadonlyArray<{ id: string }>;
  links: readonly LinkEnds[];
  nodeName: (id: string) => string;
}

export type SelectOnMap = (kind: "node" | "link", id: string) => void;

/** Unsent work. The application keeps it while the page is closed. */
export interface AnalysisSession {
  /** The next question is about what the map shows now. */
  takeView: boolean;
  threadId: string | null;
  text: string;
  scope: QuestionScope | null;
  /** A preview belongs to one exact question. A repeated send starts it only once. */
  prepared: { key: string; preview: PreviewView } | null;
}

export const newSession = (): AnalysisSession => ({
  takeView: false,
  threadId: null,
  text: "",
  scope: null,
  prepared: null,
});
