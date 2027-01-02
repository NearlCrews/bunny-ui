import type { TrafficVisibility } from "./traffic-visibility";

export interface SceneNode {
  id: string;
  name: string;
  protocol: "meshtastic" | "meshcore";
  watched: boolean;
  /** The person's own radio. */
  own?: boolean;
  /** Something about it needs a look, and the list says what. */
  look?: boolean;
  /** An own radio heard it without a relay. */
  direct?: boolean;
  /** Milliseconds, to name the most recent radios first. */
  lastHeard?: number;
  freshness?: "fresh" | "stale" | "unknown";
  position: {
    longitude: number;
    latitude: number;
    precision_m?: number | null;
    precision_bounds?: {
      west: number;
      south: number;
      east: number;
      north: number;
    } | null;
    freshness?: "fresh" | "stale" | "unknown";
  } | null;
}

export interface SceneLink {
  id: string;
  transmitter: string;
  receiver: string;
  evidence: string;
  snr_db: number | null;
  observed_at?: string;
  freshness_seconds?: number | null;
  /** A completed request names this neighbor in the time range being viewed. */
  requestedNeighbor?: boolean;
}

/**
 * Own: at least one end is the person's own radio. Opened: not own, and one end
 * is the radio that the person opened. Other: every other line.
 */
export type LineOwner = "own" | "opened" | "other";

/** A line as it is drawn. */
export interface DrawnLink extends SceneLink {
  owner: LineOwner;
}

export interface Scene {
  nodes: SceneNode[];
  links: SceneLink[];
  /** The opened radio. It stays while one of its lines is selected. */
  selected: string | null;
  /** The link whose page is open. */
  selectedLink?: string | null;
  /** Null: every line in a small mesh, otherwise only the near ones. */
  showAllLinks: boolean | null;
  /** Set only when the server could not send every report. */
  reports?: { loaded: number; total: number };
  linkReferenceTime?: number;
  liveLinkAges?: boolean;
  focusedReporter?: string;
  /** Which kinds of traffic lines are shown on the geographic map. */
  trafficVisibility?: TrafficVisibility;
}

export type RenderMode = "map" | "topology";
export interface RenderState {
  phase: "loading" | "ready" | "failed";
  webgl2: boolean;
  message: string;
  renderedRevision: number;
  /** What is in effect, also when the person did not choose. */
  showsAll: boolean;
  /** The known lines between drawn radios, before a choice or the limit hides some. */
  drawableLinkCount: number;
  /** One of the radios is the person's own. */
  hasOwn: boolean;
  visibleLinkCount: number;
  visibleNodeCount: number;
  renderedEvidencePatterns?: number[];
}
/** What the control for groups says about the map in view. */
export interface Grouping {
  groups: number;
  /** The distance on the screen now, and what it is on the ground. */
  pixels: number;
  meters: number;
}
export interface Point {
  x: number;
  y: number;
}
export interface Place {
  longitude: number;
  latitude: number;
}
export interface Edges {
  top: number;
  right: number;
  bottom: number;
  left: number;
}
/** A radio that a press on the map can put somewhere. */
export interface Placing {
  id: string;
  name: string;
}
/** What a layer above the map needs to follow the picture. */
export interface MapOverlay {
  /** Puts a layer above the map and below the names of the radios. */
  mount(canvas: HTMLCanvasElement): void;
  /** Where radios are drawn now: at their own place, or at the group that holds them. */
  places(ids: ReadonlySet<string>): Promise<ReadonlyMap<string, Place>>;
  project(place: Place): Point;
  /** The geographic zoom used to size route strokes in screen pixels. */
  zoomLevel(): number;
  /** Tells when the picture moved, and when it rests and groups may be others. */
  follow(listener: (resting: boolean) => void): () => void;
  /** The lines between radios step back. */
  calm(on: boolean): void;
  /** Moves the map only if one of these radios is out of sight. */
  reveal(ids: ReadonlySet<string>): void;
}
export interface Renderer {
  overlay?: MapOverlay;
  update(scene: Scene): void;
  recolor(): void;
  zoom(direction: 1 | -1): void;
  pan(horizontal: number, vertical: number): void;
  reset(): void;
  /** Frames every own radio that has a position. */
  frameOwn?(): void;
  /** How many pixels at each edge the panel covers. A graph lies beside the panel. */
  cover?(edges: Edges): void;
  /** Radios within this many pixels become one group. */
  group?(pixels: number): void;
  center?(point: Point): void;
  /** Where on the ground a point of the picture lies. */
  locate?(point: Point): Place;
  dispose(): void;
}
export interface RendererCallbacks {
  report(state: RenderState): void;
  select(id: string): void;
  choose(nodes: SceneNode[]): void;
  selectLink?(id: string): void;
  /** A secondary press or keyboard request for map choices at a point. */
  open?(point: Point): void;
  /** A primary press on a place without a radio or a line. */
  empty?(point: Point): void;
  grouped?(grouping: Grouping): void;
}
