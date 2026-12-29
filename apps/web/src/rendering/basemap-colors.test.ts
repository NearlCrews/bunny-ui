import type { LayerSpecification, StyleSpecification } from "maplibre-gl";
import { describe, expect, it } from "vitest";
import { basemapPaint, themeBasemap } from "./basemap-colors";

const colors = {
  land: "#1c2426",
  green: "#202c2a",
  water: "#33434a",
  building: "#222b2d",
  road: "#3d4b4f",
  border: "#2f3b3e",
  place: "#a3b1ae",
  waterName: "#9fb6bd",
  labelHalo: "#1c2426",
};

describe("basemap theme", () => {
  it.each([
    ["water", "water", colors.water],
    ["park", "park", colors.green],
    ["wood", "landuse", colors.green],
    ["grass", "landuse", colors.green],
    ["landcover_glacier", "landcover", colors.green],
    ["land", "grass", colors.green],
    ["road_area_pier", "transportation", colors.land],
    ["road_area_major", "transportation", colors.land],
    ["building", "building", colors.building],
  ])("chooses the fill for %s", (id, sourceLayer, color) => {
    expect(
      basemapPaint(
        { id, type: "fill", source: "tiles", "source-layer": sourceLayer },
        colors,
      ),
    ).toEqual({ "fill-color": color });
  });

  it.each([
    ["waterway", colors.water],
    ["transportation", colors.road],
    ["boundary", colors.border],
  ])("chooses the line color for %s", (sourceLayer, color) => {
    expect(
      basemapPaint(
        {
          id: "line",
          type: "line",
          source: "tiles",
          "source-layer": sourceLayer,
        },
        colors,
      ),
    ).toEqual({ "line-color": color });
  });

  it.each([
    ["water", colors.waterName],
    ["waterway", colors.waterName],
    ["water_name", colors.waterName],
    ["place", colors.place],
    ["transportation_name", colors.place],
  ])("chooses the label and halo paint for %s", (sourceLayer, color) => {
    expect(
      basemapPaint(
        {
          id: "label",
          type: "symbol",
          source: "tiles",
          "source-layer": sourceLayer,
        },
        colors,
      ),
    ).toEqual({
      "text-color": color,
      "text-halo-color": colors.labelHalo,
      "text-halo-width": 1.2,
      "text-halo-blur": 0,
    });
  });

  it("removes shield layers and preserves unrelated style properties", () => {
    const background = { id: "background", type: "background" } as const;
    const buildings: LayerSpecification = {
      id: "building",
      type: "fill",
      source: "tiles",
      "source-layer": "building",
      paint: { "fill-outline-color": "#ffffff", "fill-opacity": 0.6 },
    };
    const style: StyleSpecification = {
      version: 8,
      sources: { tiles: { type: "vector", tiles: [] } },
      transition: { duration: 500, delay: 100 },
      layers: [
        background,
        buildings,
        { id: "highway-shield-us", type: "symbol", source: "tiles" },
        { id: "road_shield_us", type: "symbol", source: "tiles" },
      ],
    };
    expect(themeBasemap(style, colors)).toEqual({
      ...style,
      transition: { duration: 0, delay: 0 },
      layers: [
        { ...background, paint: { "background-color": colors.land } },
        {
          ...buildings,
          paint: {
            "fill-color": colors.building,
            "fill-outline-color": colors.border,
            "fill-opacity": 0.6,
          },
        },
      ],
    });
    expect(style.layers).toHaveLength(4);
  });
});
