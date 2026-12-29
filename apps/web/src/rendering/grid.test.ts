import { describe, expect, it } from "vitest";
import { coordinateGrid } from "./grid";

describe("offline geographic grid", () => {
  it("shows bounded grid lines at both global and local fixture scales", () => {
    const global = coordinateGrid({
      west: -180,
      east: 180,
      south: -85,
      north: 85,
    });
    const local = coordinateGrid({
      west: 10.96,
      east: 11.24,
      south: 45.02,
      north: 45.18,
    });
    for (const grid of [global, local]) {
      expect(grid.data.features.length).toBeGreaterThanOrEqual(4);
      expect(grid.data.features.length).toBeLessThanOrEqual(16);
      expect(
        grid.data.features
          .flatMap((feature) => feature.geometry.coordinates)
          .flat()
          .every(Number.isFinite),
      ).toBe(true);
    }
    expect(local.longitudeStep).toBeLessThan(0.1);
    expect(local.latitudeStep).toBeLessThan(0.1);
    expect(local.description).toContain("The grid lines are");
    expect(
      local.data.features.some(
        (feature) =>
          Math.abs((feature.geometry.coordinates[0]?.[0] ?? 0) - 11.1) < 1e-9,
      ),
    ).toBe(true);
  });

  it("splits antimeridian viewport grid lines cleanly within standard longitude bounds", () => {
    for (const bounds of [
      { west: 178, east: 182, south: 8, north: 12 },
      { west: 178, east: -178, south: 8, north: 12 },
    ]) {
      const grid = coordinateGrid(bounds);
      expect(grid.data.features.length).toBeGreaterThanOrEqual(4);
      for (const feature of grid.data.features) {
        const startLon = feature.geometry.coordinates[0]?.[0] ?? 0;
        const endLon = feature.geometry.coordinates[1]?.[0] ?? 0;
        expect(startLon).toBeGreaterThanOrEqual(-180);
        expect(startLon).toBeLessThanOrEqual(180);
        expect(endLon).toBeGreaterThanOrEqual(-180);
        expect(endLon).toBeLessThanOrEqual(180);
        expect(Math.abs(endLon - startLon)).toBeLessThanOrEqual(180);
      }
    }
  });
});
