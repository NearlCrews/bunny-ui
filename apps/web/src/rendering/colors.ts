export function rendererColors() {
  const style = getComputedStyle(document.documentElement);
  const color = (role: string): string => {
    const value = style.getPropertyValue(`--color-${role}`).trim();
    if (!value) throw new Error(`Missing renderer color: ${role}`);
    return value;
  };
  if (matchMedia("(forced-colors: active)").matches) {
    const resolve = (value: string): string => {
      const element = document.createElement("span");
      element.style.color = value;
      document.body.append(element);
      const result = getComputedStyle(element).color;
      element.remove();
      return result;
    };
    const canvas = resolve("Canvas");
    const text = resolve("CanvasText");
    return {
      canvas,
      text,
      muted: text,
      selected: resolve("Highlight"),
      backplate: canvas,
      own: text,
      look: text,
      mark: canvas,
      ring: canvas,
      fresh: text,
      line: text,
      lineOpened: text,
      lineOther: text,
      lineTrace: text,
      lineLost: text,
      cluster: canvas,
      clusterBorder: text,
      clusterText: text,
      outline: text,
      inferred: text,
      stale: text,
      land: canvas,
      green: canvas,
      water: canvas,
      building: canvas,
      road: text,
      border: text,
      place: text,
      waterName: text,
      labelHalo: canvas,
    };
  }
  return {
    canvas: color("background-canvas"),
    text: color("text-primary"),
    muted: color("text-secondary"),
    selected: color("selection-indicator"),
    backplate: color("marker-backplate"),
    own: color("marker-own"),
    look: color("attention-marker"),
    mark: color("attention-mark"),
    ring: color("attention-ring"),
    fresh: color("marker-fresh"),
    line: color("map-line"),
    lineOpened: color("map-lineOpened"),
    lineOther: color("map-lineOther"),
    lineTrace: color("map-lineTrace"),
    lineLost: color("map-lineLost"),
    cluster: color("cluster-fill"),
    clusterBorder: color("cluster-border"),
    clusterText: color("cluster-text"),
    outline: color("border-control"),
    inferred: color("evidence-inferred"),
    stale: color("marker-stale"),
    land: color("map-land"),
    green: color("map-green"),
    water: color("map-water"),
    building: color("map-building"),
    road: color("map-road"),
    border: color("map-border"),
    place: color("map-place"),
    waterName: color("map-waterName"),
    labelHalo: color("map-labelHalo"),
  };
}
export type RendererColors = ReturnType<typeof rendererColors>;
