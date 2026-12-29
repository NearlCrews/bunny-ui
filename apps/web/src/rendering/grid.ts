import type { FeatureCollection, LineString } from "geojson";

export interface GridBounds {
  west: number;
  east: number;
  south: number;
  north: number;
}
function spacing(span: number): number {
  const raw = Math.max(0.00000001, span / 6);
  const power = 10 ** Math.floor(Math.log10(raw));
  return (
    (raw / power <= 1 ? 1 : raw / power <= 2 ? 2 : raw / power <= 5 ? 5 : 10) *
    power
  );
}

function wrapLongitude(longitude: number): number {
  if (longitude >= -180 && longitude <= 180) return longitude;
  const wrapped = ((((longitude + 180) % 360) + 360) % 360) - 180;
  return wrapped === -180 && longitude > 0 ? 180 : wrapped;
}

export function coordinateGrid(bounds: GridBounds) {
  const west = Math.max(-540, bounds.west);
  const rawEast = bounds.east < bounds.west ? bounds.east + 360 : bounds.east;
  const east = Math.min(west + 360, rawEast);
  const south = Math.max(-85, bounds.south);
  const north = Math.min(85, bounds.north);
  const longitudeStep = spacing(east - west);
  const latitudeStep = spacing(north - south);
  const data: FeatureCollection<LineString> = {
    type: "FeatureCollection",
    features: [],
  };
  const seenMeridians = new Set<string>();
  for (
    let longitude = Math.ceil(west / longitudeStep) * longitudeStep;
    longitude <= east + longitudeStep / 100;
    longitude += longitudeStep
  ) {
    const normalized = wrapLongitude(longitude);
    const key = normalized.toFixed(6);
    if (seenMeridians.has(key)) continue;
    seenMeridians.add(key);
    data.features.push({
      type: "Feature",
      properties: {},
      geometry: {
        type: "LineString",
        coordinates: [
          [normalized, south],
          [normalized, north],
        ],
      },
    });
  }
  const span = east - west;
  const horizontalSegments: [number, number][] = [];
  if (span >= 360 - 1e-9) {
    horizontalSegments.push([-180, 180]);
  } else {
    const start = ((((west + 180) % 360) + 360) % 360) - 180;
    const end = start + span;
    if (end <= 180) {
      horizontalSegments.push([start, end]);
    } else {
      if (start < 180) horizontalSegments.push([start, 180]);
      const wrappedEnd = end - 360;
      if (wrappedEnd > -180) horizontalSegments.push([-180, wrappedEnd]);
    }
  }
  for (
    let latitude = Math.ceil(south / latitudeStep) * latitudeStep;
    latitude <= north + latitudeStep / 100;
    latitude += latitudeStep
  )
    for (const [segWest, segEast] of horizontalSegments)
      data.features.push({
        type: "Feature",
        properties: {},
        geometry: {
          type: "LineString",
          coordinates: [
            [segWest, latitude],
            [segEast, latitude],
          ],
        },
      });
  const degrees = (value: number): string =>
    `${value.toLocaleString("en-US", { maximumFractionDigits: 8 })}°`;
  return {
    data,
    longitudeStep,
    latitudeStep,
    description: `The grid lines are ${degrees(longitudeStep)} of longitude and ${degrees(latitudeStep)} of latitude apart.`,
  };
}
