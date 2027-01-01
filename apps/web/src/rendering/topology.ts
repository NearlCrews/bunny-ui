import { MultiDirectedGraph } from "graphology";
import Sigma from "sigma";
import {
  extremityArrow,
  pathCurved,
  pathLine,
  sdfCircle,
  sdfDiamond,
} from "sigma/rendering";
import type { SigmaOptions } from "sigma/types";
import { type RendererColors, rendererColors } from "./colors";
import type {
  LineOwner,
  Renderer,
  RendererCallbacks,
  Scene,
} from "./contracts";
import {
  FARTHEST_VIEW,
  type Frame,
  frameBox,
  frameGraph,
  markerScale,
  markersOf,
  NAME_PADDING,
  NAME_SIZE,
  type NameSide,
  placeNames,
} from "./graph-view";
import type { LayoutPoint, LayoutRequest, LayoutResponse } from "./layout";
import { GRAPH_WIDTHS, OWNER_COLORS } from "./line-look";
import { GRAPH_TOO_LARGE, stopped } from "./messages";
import { FrameProgress } from "./progress";
import {
  evidenceKind,
  markerState,
  prepareScene,
  resolveFreshness,
} from "./scene";
import { evidenceLayer, hollowArrow, markerLayer } from "./topology-primitives";

/** Names change and radios come and go, so the widths of old names must not stay. */
const MAX_WIDTHS = 10_000;

/** Measures a name like the library does, letter by letter. */
function createRuler(font: string): (text: string) => number {
  const context = document.createElement("canvas").getContext("2d");
  if (context) {
    context.font = `${NAME_SIZE}px ${font}`;
    context.fontKerning = "none";
  }
  const widths = new Map<string, number>();
  return (text) => {
    const known = widths.get(text);
    if (known !== undefined) return known;
    const width =
      context?.measureText(text).width ?? text.length * NAME_SIZE * 0.7;
    if (widths.size >= MAX_WIDTHS) widths.clear();
    widths.set(text, width);
    return width;
  };
}

/** More lines than this are thinner. */
const MANY_LINES = 100;

function topologyStyles(
  graph: MultiDirectedGraph,
  colors: RendererColors,
  font: string,
): NonNullable<SigmaOptions["styles"]> {
  return {
    stage: { background: colors.canvas },
    nodes: {
      shape: { attribute: "shape" },
      color: (attributes) =>
        attributes.state === "old"
          ? attributes.freshness === "unknown"
            ? colors.muted
            : colors.stale
          : colors[attributes.state as "own" | "look" | "fresh"],
      size: { attribute: "size" },
      label: { attribute: "label" },
      labelColor: colors.text,
      labelFont: font,
      labelSize: NAME_SIZE,
      labelPosition: (attributes) => attributes.nameSide ?? "above",
      // The library does not compare the size of names, so this module decides.
      labelVisibility: (attributes) =>
        attributes.nameSide ? "visible" : "hidden",
      labelBackgroundColor: colors.backplate,
      labelBackgroundPadding: NAME_PADDING,
      backdropVisibility: "visible",
      backdropArea: "node",
      backdropColor: colors.backplate,
      backdropBorderColor: (attributes) =>
        attributes.selected
          ? colors.selected
          : attributes.state === "look"
            ? colors.ring
            : colors.backplate,
      backdropBorderWidth: (attributes) =>
        attributes.selected ? 2 : attributes.state === "look" ? 1 : 0,
      backdropPadding: (attributes) => (attributes.selected ? 4 : 2),
      backdropShadowBlur: 0,
    },
    edges: {
      color: (attributes) =>
        attributes.kind === "inferred"
          ? colors.inferred
          : colors[OWNER_COLORS[attributes.owner as LineOwner]],
      size: (attributes) =>
        attributes.chosen
          ? 3
          : GRAPH_WIDTHS[attributes.owner as LineOwner] -
            (graph.size > MANY_LINES ? 0.5 : 0),
      path: "line",
      parallelPath: "curved",
      parallelSpread: 0.3,
      head: { attribute: "head" },
    },
  };
}

export function createTopology(
  container: HTMLDivElement,
  initial: Scene,
  callbacks: RendererCallbacks,
): Renderer {
  const progress = new FrameProgress(callbacks.report);
  let scene = initial;
  let prepared = prepareScene(scene, "topology");
  let appliedRevision = 0;
  let layoutKey = "";
  let requestedLayoutKey = "";
  let positions: Map<string, LayoutPoint> | null = null;
  let layoutTimer: ReturnType<typeof setTimeout> | undefined;
  const graph = new MultiDirectedGraph();
  const font = getComputedStyle(container).fontFamily || "sans-serif";
  const measure = createRuler(font);
  let frame: Frame | null = null;
  let markers: ReturnType<typeof markersOf> = [];
  let names = new Map<string, NameSide>();
  const renderer = new Sigma(graph, container, {
    primitives: {
      nodes: {
        shapes: [sdfCircle(), sdfDiamond()],
        layers: [markerLayer()],
        variables: { hollow: { type: "number", default: 0 } },
      },
      edges: {
        paths: [pathLine(), pathCurved()],
        extremities: [
          extremityArrow({ lengthRatio: 8, widthRatio: 6, margin: 8 }),
          hollowArrow(),
        ],
        layers: [evidenceLayer()],
        variables: { evidencePattern: { type: "number", default: 0 } },
      },
    },
    styles: topologyStyles(graph, rendererColors(), font),
    settings: {
      itemSizesReference: "screen",
      zoomToSizeRatioFunction: markerScale,
      // The frame of the graph has the room for names.
      stagePadding: 0,
      maxCameraRatio: FARTHEST_VIEW,
      renderLabels: true,
      enableCameraRotation: false,
      enableCameraMouseRotation: false,
      enableEdgeEvents: true,
    },
  });
  let worker: Worker;
  try {
    worker = new Worker(new URL("./layout.worker.ts", import.meta.url), {
      type: "module",
    });
  } catch (error) {
    renderer.kill();
    throw error;
  }

  function draw(revision: number): void {
    if (
      !positions ||
      progress.disposed ||
      progress.failed ||
      revision !== progress.revision
    )
      return;
    graph.clear();
    const { width, height } = renderer.getDimensions();
    frame = frameGraph(positions.values(), width, height);
    renderer.setCustomBBox(frameBox(frame));
    markers = markersOf(scene, prepared, positions, frame, measure);
    names = placeNames(markers, frame, renderer.getCamera().getState(), names);
    for (const { id, node, x, y, size, label } of markers) {
      const freshness = resolveFreshness(node.freshness);
      graph.addNode(id, {
        x,
        y,
        label,
        nameSide: names.get(id),
        shape: node.protocol === "meshtastic" ? "circle" : "diamond",
        hollow: freshness === "stale" ? 1 : freshness === "unknown" ? 2 : 0,
        freshness,
        state: markerState(node),
        selected: id === scene.selected,
        size,
      });
    }
    const patterns = {
      local: 0,
      gateway: 0,
      neighbor: 1,
      route: 2,
      inferred: 3,
      other: 4,
    };
    for (const link of prepared.links)
      if (graph.hasNode(link.transmitter) && graph.hasNode(link.receiver)) {
        const kind = evidenceKind(link.evidence);
        graph.addEdgeWithKey(link.id, link.transmitter, link.receiver, {
          evidencePattern: patterns[kind],
          head: kind === "gateway" ? "hollow_arrow" : "arrow",
          kind,
          owner: link.owner,
          chosen: link.id === scene.selectedLink,
        });
      }
    appliedRevision = revision;
    renderer.scheduleRefresh();
  }

  /** Another view has room for other names. */
  function rename(): void {
    if (!frame || progress.disposed || progress.failed) return;
    const before = names;
    names = placeNames(markers, frame, renderer.getCamera().getState(), before);
    for (const id of new Set([...before.keys(), ...names.keys()]))
      if (before.get(id) !== names.get(id) && graph.hasNode(id))
        graph.setNodeAttribute(id, "nameSide", names.get(id));
  }

  function apply(): void {
    if (progress.disposed || progress.failed) return;
    prepared = prepareScene(scene, "topology");
    const key = JSON.stringify([
      prepared.nodes.map((node) => [node.id, node.protocol]),
      prepared.layoutLinks.map((link) => [link.transmitter, link.receiver]),
    ]);
    if (key === layoutKey && positions) {
      draw(progress.revision);
      return;
    }
    requestedLayoutKey = key;
    const revision = progress.revision;
    const request: LayoutRequest = {
      revision,
      nodes: prepared.nodes.map(({ id, protocol }) => ({ id, protocol })),
      links: prepared.layoutLinks.map(({ transmitter, receiver }) => ({
        transmitter,
        receiver,
      })),
      aspect: container.clientWidth / (container.clientHeight || 1),
    };
    clearTimeout(layoutTimer);
    layoutTimer = setTimeout(() => {
      if (progress.revision === revision) {
        worker.terminate();
        progress.fail(GRAPH_TOO_LARGE);
      }
    }, 2_000);
    worker.postMessage(request);
  }
  worker.onmessage = ({ data }: MessageEvent<LayoutResponse>) => {
    if (
      progress.disposed ||
      progress.failed ||
      data.revision !== progress.revision
    )
      return;
    clearTimeout(layoutTimer);
    if ("error" in data) {
      worker.terminate();
      progress.fail(data.error);
      return;
    }
    layoutKey = requestedLayoutKey;
    positions = new Map(data.positions);
    draw(data.revision);
  };
  worker.onerror = () => {
    clearTimeout(layoutTimer);
    worker.terminate();
    progress.fail(stopped("graph"));
  };
  const rendered = (): void => {
    if (
      progress.disposed ||
      progress.failed ||
      appliedRevision !== progress.revision
    )
      return;
    let links = 0;
    const resolvedPatterns = new Set<number>();
    graph.forEachEdge((id) => {
      const data = renderer.getEdgeDisplayData(id);
      if (data?.visibility === "visible") {
        links += 1;
        const pattern = (data as unknown as { evidencePattern?: number })
          .evidencePattern;
        if (typeof pattern === "number") resolvedPatterns.add(pattern);
      }
    });
    progress.frame(
      appliedRevision,
      links,
      graph.order,
      renderer.getWebGLContext(),
      `The graph shows which radios hear each other, not where they are. ${prepared.message}`,
      [...resolvedPatterns].sort((a, b) => a - b),
      prepared,
    );
  };
  const selected = ({ node }: { node: string }): void => {
    if (!progress.disposed && !progress.failed) callbacks.select(node);
  };
  const selectedEdge = ({ edge }: { edge: string }): void => {
    if (!progress.disposed && !progress.failed && graph.hasEdge(edge))
      callbacks.selectLink?.(edge);
  };
  const lost = (): void => progress.fail(stopped("graph"));
  renderer.on("afterRender", rendered);
  renderer.on("clickNode", selected);
  renderer.on("clickEdge", selectedEdge);
  renderer.on("webglContextLost", lost);
  const camera = renderer.getCamera();
  camera.on("updated", rename);
  const resize = new ResizeObserver(() => {
    if (progress.disposed || progress.failed) return;
    renderer.resize();
    if (appliedRevision === progress.revision) draw(appliedRevision);
    else renderer.scheduleRefresh();
  });
  resize.observe(container);
  apply();
  return {
    update(next) {
      if (next === scene || progress.disposed || progress.failed) return;
      scene = next;
      progress.request();
      apply();
    },
    recolor() {
      if (progress.disposed || progress.failed) return;
      renderer.setStyles(topologyStyles(graph, rendererColors(), font));
    },
    zoom(direction) {
      if (progress.failed) return;
      camera.setState({
        ratio: camera.getState().ratio * (direction > 0 ? 0.7 : 1.4),
      });
    },
    pan(horizontal, vertical) {
      if (progress.failed) return;
      const state = camera.getState();
      camera.setState({
        x: state.x + horizontal * 0.1 * state.ratio,
        y: state.y - vertical * 0.1 * state.ratio,
      });
    },
    reset() {
      if (!progress.failed)
        camera.setState({ x: 0.5, y: 0.5, ratio: 1, angle: 0 });
    },
    dispose() {
      if (progress.disposed) return;
      progress.dispose();
      clearTimeout(layoutTimer);
      worker.terminate();
      resize.disconnect();
      renderer.off("afterRender", rendered);
      renderer.off("clickNode", selected);
      renderer.off("clickEdge", selectedEdge);
      renderer.off("webglContextLost", lost);
      camera.off("updated", rename);
      renderer.kill();
    },
  };
}
