import { DirectedGraph } from "graphology";
import Sigma from "sigma";
import {
  extremityArrow,
  layerFill,
  pathLine,
  sdfCircle,
  sdfDiamond,
} from "sigma/rendering";
import { links, nodeById, nodes } from "../fixtures";
import { colors } from "../tokens";
import type { Renderer, ReportState, SelectNode } from "./contracts";
import { FrameProgress } from "./progress";

export function createTopology(
  container: HTMLDivElement,
  report: ReportState,
  selectNode: SelectNode,
): Renderer {
  const progress = new FrameProgress(report);
  let appliedRevision = progress.revision;
  let selectedId = nodes[0]?.id ?? "";
  let allLinks = false;
  const graph = new DirectedGraph();
  for (const node of nodes) {
    graph.addNode(node.id, {
      x: node.x,
      y: node.y,
      label: node.watched ? node.name : "",
      shape: node.protocol === "Meshtastic" ? "circle" : "diamond",
      color: colors.marker,
      size: node.watched ? 6 : 3,
      selected: node.id === selectedId,
    });
  }
  for (const link of links) {
    graph.addEdgeWithKey(link.id, link.transmitter, link.receiver, {
      visible: link.transmitter === selectedId || link.receiver === selectedId,
    });
  }
  const renderer = new Sigma(graph, container, {
    primitives: {
      nodes: { shapes: [sdfCircle(), sdfDiamond()], layers: [layerFill()] },
      edges: { paths: [pathLine()], extremities: [extremityArrow()] },
    },
    styles: {
      stage: { background: colors.canvas },
      nodes: {
        shape: { attribute: "shape" },
        color: { attribute: "color" },
        size: { attribute: "size" },
        label: { attribute: "label" },
        labelColor: colors.text,
        labelFont: "sans-serif",
        labelSize: 13,
        backdropVisibility: (attributes) =>
          attributes.selected ? "visible" : "hidden",
        backdropArea: "node",
        backdropColor: colors.backplate,
        backdropBorderColor: colors.selected,
        backdropBorderWidth: 2,
        backdropPadding: 4,
        backdropShadowBlur: 0,
      },
      edges: {
        color: colors.text,
        size: 1,
        head: "arrow",
        visibility: {
          attribute: "visible",
          dict: { true: "visible", false: "hidden" },
        },
      },
    },
    settings: {
      itemSizesReference: "screen",
      renderLabels: true,
      enableCameraRotation: false,
      enableCameraMouseRotation: false,
    },
  });
  renderer.on("afterRender", () => {
    if (progress.disposed || progress.failed) return;
    let visibleLinkCount = 0;
    graph.forEachEdge((edge) => {
      if (renderer.getEdgeDisplayData(edge)?.visibility === "visible")
        visibleLinkCount += 1;
    });
    progress.frame(
      appliedRevision,
      visibleLinkCount,
      renderer.getWebGLContext(),
      "Sigma rendered the latest synthetic topology with WebGL2.",
    );
  });
  renderer.on("webglContextLost", () => {
    progress.fail("The topology WebGL2 context was lost. Use the node list.");
  });
  renderer.on("clickNode", ({ node }) => {
    if (!progress.disposed && !progress.failed) selectNode(node);
  });
  renderer.scheduleRefresh();

  return {
    select(nodeId, showAllLinks) {
      if (
        progress.disposed ||
        progress.failed ||
        (nodeId === selectedId && showAllLinks === allLinks)
      )
        return;
      progress.request();
      graph.setNodeAttribute(
        selectedId,
        "size",
        nodeById.get(selectedId)?.watched ? 6 : 3,
      );
      graph.setNodeAttribute(selectedId, "selected", false);
      selectedId = nodeId;
      allLinks = showAllLinks;
      graph.setNodeAttribute(nodeId, "size", 8);
      graph.setNodeAttribute(nodeId, "selected", true);
      for (const link of links) {
        graph.setEdgeAttribute(
          link.id,
          "visible",
          allLinks ||
            link.transmitter === selectedId ||
            link.receiver === selectedId,
        );
      }
      appliedRevision = progress.revision;
      renderer.scheduleRefresh();
    },
    zoom(direction) {
      const camera = renderer.getCamera();
      camera.setState({
        ratio: camera.getState().ratio * (direction > 0 ? 0.7 : 1.4),
      });
    },
    reset() {
      renderer.getCamera().setState({ x: 0.5, y: 0.5, ratio: 1, angle: 0 });
    },
    dispose() {
      progress.dispose();
      renderer.kill();
    },
  };
}
