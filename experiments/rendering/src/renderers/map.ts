import type { FeatureCollection, LineString, Point } from "geojson";
import { type GeoJSONSource, Map as MapLibre, setWorkerUrl } from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { links, nodeById, nodes } from "../fixtures";
import { colors } from "../tokens";
import type { Renderer, ReportState, SelectNode } from "./contracts";
import { FrameProgress } from "./progress";
import "maplibre-gl/dist/maplibre-gl.css";

setWorkerUrl(workerUrl);

function marker(protocol: string, selected: boolean): ImageData {
  const canvas = document.createElement("canvas");
  canvas.width = 40;
  canvas.height = 40;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Marker drawing is unavailable.");
  context.fillStyle = colors.backplate;
  context.beginPath();
  context.arc(20, 20, selected ? 19 : 12, 0, Math.PI * 2);
  context.fill();
  if (selected) {
    context.strokeStyle = colors.selected;
    context.lineWidth = 2;
    context.beginPath();
    context.arc(20, 20, 17, 0, Math.PI * 2);
    context.stroke();
  }
  context.fillStyle = colors.marker;
  context.beginPath();
  if (protocol === "Meshtastic") context.arc(20, 20, 9, 0, Math.PI * 2);
  else {
    context.moveTo(20, 8);
    context.lineTo(32, 20);
    context.lineTo(20, 32);
    context.lineTo(8, 20);
    context.closePath();
  }
  context.fill();
  return context.getImageData(0, 0, 40, 40);
}

function arrow(): ImageData {
  const canvas = document.createElement("canvas");
  canvas.width = 20;
  canvas.height = 20;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Arrow drawing is unavailable.");
  context.fillStyle = colors.text;
  context.beginPath();
  context.moveTo(17, 10);
  context.lineTo(4, 3);
  context.lineTo(4, 17);
  context.closePath();
  context.fill();
  return context.getImageData(0, 0, 20, 20);
}

export function createMap(
  container: HTMLDivElement,
  report: ReportState,
  selectNode: SelectNode,
): Renderer {
  const progress = new FrameProgress(report);
  let loaded = false;
  let updating = false;
  let appliedRevision = 0;
  let renderedSourceRevision = 0;
  let appliedLinkCount = 0;
  let selectedId = nodes[0]?.id ?? "";
  let allLinks = false;
  const map = new MapLibre({
    container,
    style: {
      version: 8,
      sources: {},
      layers: [
        {
          id: "background",
          type: "background",
          paint: { "background-color": colors.canvas },
        },
      ],
    },
    center: [0, 0],
    zoom: 6,
    attributionControl: false,
    pitchWithRotate: false,
    dragRotate: false,
    fadeDuration: 0,
  });

  function pointData(fixed: boolean): FeatureCollection<Point> {
    return {
      type: "FeatureCollection",
      features: nodes
        .filter((node) => (node.watched || node.id === selectedId) === fixed)
        .map((node) => ({
          type: "Feature",
          id: node.id,
          geometry: {
            type: "Point",
            coordinates: [node.longitude, node.latitude],
          },
          properties: {
            id: node.id,
            protocol: node.protocol,
            selected: node.id === selectedId,
          },
        })),
    };
  }

  function linkData(): FeatureCollection<LineString> {
    return {
      type: "FeatureCollection",
      features: links
        .filter(
          (link) =>
            allLinks ||
            link.transmitter === selectedId ||
            link.receiver === selectedId,
        )
        .map((link) => {
          const from = nodeById.get(link.transmitter);
          const to = nodeById.get(link.receiver);
          if (!from || !to) throw new Error("Missing link position.");
          return {
            type: "Feature",
            id: link.id,
            geometry: {
              type: "LineString",
              coordinates: [
                [from.longitude, from.latitude],
                [to.longitude, to.latitude],
              ],
            },
            properties: { evidence: link.evidence },
          };
        }),
    };
  }

  function fail(message: string): void {
    progress.fail(message);
  }

  async function update(): Promise<void> {
    if (!loaded || updating || progress.disposed || progress.failed) return;
    updating = true;
    try {
      while (
        !progress.disposed &&
        !progress.failed &&
        appliedRevision < progress.revision
      ) {
        const revision = progress.revision;
        const linkFeatures = linkData();
        const data: [string, FeatureCollection][] = [
          ["nodes", pointData(false)],
          ["fixed", pointData(true)],
          ["links", linkFeatures],
        ];
        await Promise.all(
          data.map(([id, features]) => {
            const source = map.getSource(id) as GeoJSONSource;
            return source.setData(features);
          }),
        );
        if (progress.disposed || progress.failed) return;
        if (revision !== progress.revision) continue;
        appliedRevision = revision;
        appliedLinkCount = linkFeatures.features.length;
        map.triggerRepaint();
      }
    } catch {
      fail("Map data could not be updated. The node list remains available.");
    } finally {
      updating = false;
    }
  }

  const load = map.on("load", () => {
    if (progress.disposed || progress.failed) return;
    try {
      for (const protocol of ["Meshtastic", "MeshCore"]) {
        for (const selected of [false, true]) {
          map.addImage(`${protocol}-${selected}`, marker(protocol, selected), {
            pixelRatio: 2,
          });
        }
      }
      map.addImage("direction-arrow", arrow(), { pixelRatio: 2 });
      map.addSource("nodes", {
        type: "geojson",
        data: pointData(false),
        promoteId: "id",
        cluster: true,
        clusterRadius: 35,
        clusterMaxZoom: 10,
      });
      map.addSource("fixed", {
        type: "geojson",
        data: pointData(true),
        promoteId: "id",
      });
      map.addSource("links", { type: "geojson", data: linkData() });
      map.addLayer({
        id: "links-direct",
        type: "line",
        source: "links",
        filter: ["==", ["get", "evidence"], "Local reception"],
        paint: {
          "line-color": colors.text,
          "line-width": 1.5,
          "line-opacity": 0.65,
        },
      });
      map.addLayer({
        id: "links-reported",
        type: "line",
        source: "links",
        filter: ["==", ["get", "evidence"], "Reported neighbor"],
        paint: {
          "line-color": colors.text,
          "line-width": 1.5,
          "line-dasharray": [5, 3],
          "line-opacity": 0.65,
        },
      });
      map.addLayer({
        id: "directions",
        type: "symbol",
        source: "links",
        layout: {
          "symbol-placement": "line",
          "symbol-spacing": 100,
          "icon-image": "direction-arrow",
          "icon-allow-overlap": true,
          "icon-rotation-alignment": "map",
        },
      });
      map.addLayer({
        id: "clusters",
        type: "circle",
        source: "nodes",
        filter: ["has", "point_count"],
        paint: {
          "circle-radius": [
            "interpolate",
            ["linear"],
            ["get", "point_count"],
            2,
            10,
            100,
            22,
          ],
          "circle-color": colors.cluster,
          "circle-stroke-color": colors.outline,
          "circle-stroke-width": 2,
        },
      });
      for (const source of ["nodes", "fixed"]) {
        map.addLayer({
          id: `${source}-markers`,
          type: "symbol",
          source,
          filter: ["!", ["has", "point_count"]],
          layout: {
            "icon-image": [
              "concat",
              ["get", "protocol"],
              "-",
              ["to-string", ["get", "selected"]],
            ],
            "icon-allow-overlap": true,
            "icon-ignore-placement": true,
          },
        });
      }
      loaded = true;
      void update();
    } catch {
      fail("Map setup failed. The node list remains available.");
    }
  });
  const render = map.on("render", () => {
    if (
      !progress.disposed &&
      !progress.failed &&
      appliedRevision === progress.revision
    ) {
      renderedSourceRevision = appliedRevision;
    }
  });
  const idle = map.on("idle", () => {
    if (
      !loaded ||
      updating ||
      progress.disposed ||
      progress.failed ||
      renderedSourceRevision !== progress.revision
    )
      return;
    progress.frame(
      renderedSourceRevision,
      appliedLinkCount,
      map.getCanvas().getContext("webgl2"),
      "MapLibre rendered the latest synthetic map with WebGL2.",
    );
  });
  const click = map.on("click", (event) => {
    if (!loaded || progress.disposed || progress.failed) return;
    const features = map.queryRenderedFeatures(event.point, {
      layers: ["fixed-markers", "nodes-markers"],
    });
    if (features.length > 1) {
      if (progress.renderedRevision === progress.revision) {
        progress.frame(
          progress.renderedRevision,
          progress.visibleLinkCount,
          map.getCanvas().getContext("webgl2"),
          `${features.length} nodes overlap here. Select a specific identity in the node list.`,
        );
      }
      return;
    }
    const id = features[0]?.properties.id;
    if (typeof id === "string") selectNode(id);
  });
  const errors = map.on("error", () =>
    fail("Map rendering failed. The node list remains available."),
  );
  const contextLost = map.on("webglcontextlost", () =>
    fail("The map WebGL2 context was lost. Use the node list."),
  );

  return {
    select(nodeId, showAllLinks) {
      if (
        progress.disposed ||
        progress.failed ||
        (nodeId === selectedId && showAllLinks === allLinks)
      )
        return;
      selectedId = nodeId;
      allLinks = showAllLinks;
      progress.request();
      void update();
    },
    zoom(direction) {
      map.jumpTo({ zoom: map.getZoom() + direction });
    },
    reset() {
      map.jumpTo({ center: [0, 0], zoom: 6 });
    },
    dispose() {
      progress.dispose();
      for (const subscription of [
        load,
        render,
        idle,
        click,
        errors,
        contextLost,
      ])
        subscription.unsubscribe();
      map.remove();
    },
  };
}
