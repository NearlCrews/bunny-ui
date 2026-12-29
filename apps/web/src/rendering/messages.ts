/** What the map and the graph tell people. The surface also acts on `BACKGROUND_FAILED`. */
export const BACKGROUND_FAILED = "The map background could not load.";
export const BACKGROUND_SHOWN = "The map background is shown.";
export const NO_BACKGROUND =
  "The map has no background, only a grid and a scale.";

/** A drawing that stopped, and what still works. */
export const stopped = (what: "map" | "graph"): string =>
  `The ${what} stopped. The lists still work. Try again.`;
export const NOT_STARTED =
  "The lists still work. This happens when the browser does not allow WebGL2, for example. Try again.";
export const GRAPH_TOO_LARGE =
  "The graph took too long to draw. Filter the radios, then try again. The lists still work.";
