import type { LayerSpecification, StyleSpecification } from "maplibre-gl";
import type { RendererColors } from "./colors";

type BasemapColors = Pick<
  RendererColors,
  | "land"
  | "green"
  | "water"
  | "building"
  | "road"
  | "border"
  | "place"
  | "waterName"
  | "labelHalo"
>;

type BasemapPaint = {
  "background-color"?: string;
  "fill-color"?: string;
  "fill-outline-color"?: string;
  "line-color"?: string;
  "text-color"?: string;
  "text-halo-color"?: string;
  "text-halo-width"?: number;
  "text-halo-blur"?: number;
};

export function basemapPaint(
  layer: LayerSpecification,
  colors: BasemapColors,
): BasemapPaint {
  const source = "source-layer" in layer ? layer["source-layer"] : undefined;
  switch (layer.type) {
    case "background":
      return { "background-color": colors.land };
    case "fill": {
      let fill = colors.building;
      const green = /wood|park|grass|cover/;
      if (source === "water") fill = colors.water;
      else if (/^road[_-]area(?:[_-]|$)/.test(layer.id)) fill = colors.land;
      else if (green.test(layer.id) || green.test(source ?? ""))
        fill = colors.green;
      return {
        "fill-color": fill,
        ...(layer.paint?.["fill-outline-color"] !== undefined
          ? { "fill-outline-color": colors.border }
          : {}),
      };
    }
    case "line":
      return {
        "line-color":
          source === "waterway"
            ? colors.water
            : source === "transportation"
              ? colors.road
              : colors.border,
      };
    case "symbol":
      return {
        "text-color":
          source === "water" || source === "waterway" || source === "water_name"
            ? colors.waterName
            : colors.place,
        "text-halo-color": colors.labelHalo,
        "text-halo-width": 1.2,
        "text-halo-blur": 0,
      };
    default:
      return {};
  }
}

export function themeBasemap(
  style: StyleSpecification,
  colors: BasemapColors,
): StyleSpecification {
  return {
    ...style,
    transition: { duration: 0, delay: 0 },
    layers: style.layers.flatMap<LayerSpecification>((layer) => {
      if (/^(highway-shield|road_shield)/.test(layer.id)) return [];
      switch (layer.type) {
        case "background":
        case "fill":
        case "line":
        case "symbol":
          return [
            {
              ...layer,
              paint: { ...layer.paint, ...basemapPaint(layer, colors) },
            },
          ];
        default:
          return [layer];
      }
    }),
  };
}
