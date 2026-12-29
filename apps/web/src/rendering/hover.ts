import {
  type GeoJSONSource,
  type Map as MapLibre,
  Marker,
  type PositionAnchor,
} from "maplibre-gl";
import type { Place, SceneNode } from "./contracts";
import { labelOffset } from "./map-data";

/** The radios of a group that its label names. */
const NAMED = 3;
const HIT_PX = 4;
/** Half of the widest label, so that it stays on the map. */
const HALF_PX = 160;

type Radio = Pick<SceneNode, "name" | "position">;

interface Hover {
  /** The map can answer, and shows the current radios. */
  ready: () => boolean;
  radio: (id: string) => Radio | undefined;
  /** The label of this radio is in the picture already. */
  labelled: (id: string) => boolean;
  group: (id: number) => { place: Place; half: number } | undefined;
  layers: string[];
}

/** Which radios a group holds, as far as one line can say. */
export function groupNames(names: readonly string[], total: number): string {
  const more = total - names.length;
  return more > 0
    ? `${names.join(", ")}, and ${more.toLocaleString("en-US")} more`
    : new Intl.ListFormat("en-US").format(names);
}

/** Names the radio or the group under the pointer. The panel lists the same names. */
export function nameUnderPointer(map: MapLibre, hover: Hover): () => void {
  let marker: Marker | undefined;
  let shown = "";

  /** Beside an edge, or the panel, the label starts or ends at the marker. */
  function anchor(place: [number, number]): PositionAnchor {
    const { x } = map.project(place);
    if (x - (map.getPadding().left ?? 0) < HALF_PX) return "top-left";
    return map.getCanvas().clientWidth - x < HALF_PX ? "top-right" : "top";
  }
  function show(name: string, { longitude, latitude }: Place, below: number) {
    const element = document.createElement("div");
    element.className = "renderer-map-label renderer-map-hover";
    element.setAttribute("aria-hidden", "true");
    const text = document.createElement("bdi");
    text.textContent = name;
    element.append(text);
    const place: [number, number] = [longitude, latitude];
    marker = new Marker({ element, anchor: anchor(place), offset: [0, below] })
      .setLngLat(place)
      .addTo(map);
  }
  function clear(): void {
    shown = "";
    marker?.remove();
    marker = undefined;
    map.getCanvas().style.cursor = "";
  }
  async function nameGroup(id: number, total: number): Promise<void> {
    const leaves = await (
      map.getSource("ht-nodes") as GeoJSONSource
    ).getClusterLeaves(id, NAMED, 0);
    const group = hover.group(id);
    if (shown !== `group ${id}` || !group) return;
    const names = leaves.flatMap(
      ({ properties }) => hover.radio(String(properties?.id))?.name ?? [],
    );
    if (names.length) show(groupNames(names, total), group.place, group.half);
  }

  const moved = map.on("mousemove", ({ point: { x, y } }) => {
    const found = hover.ready()
      ? map.queryRenderedFeatures(
          [
            [x - HIT_PX, y - HIT_PX],
            [x + HIT_PX, y + HIT_PX],
          ],
          { layers: hover.layers },
        )[0]?.properties
      : undefined;
    const group = found?.cluster_id as number | undefined;
    const next = !found
      ? ""
      : group === undefined
        ? String(found.id)
        : `group ${group}`;
    if (next === shown) return;
    clear();
    if (!found) return;
    shown = next;
    map.getCanvas().style.cursor = "pointer";
    if (group === undefined) {
      const radio = hover.radio(next);
      if (radio?.position && !hover.labelled(next))
        show(radio.name, radio.position, labelOffset(false));
    }
    // The groups can change before the answer. The next movement asks again.
    else nameGroup(group, found.point_count as number).catch(() => undefined);
  });
  const left = map.on("mouseout", clear);
  const started = map.on("movestart", clear);
  return () => {
    clear();
    for (const subscription of [moved, left, started])
      subscription.unsubscribe();
  };
}
