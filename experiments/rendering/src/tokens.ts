import dark from "../../../docs/design/system/themes/dark.json";
import tokens from "../../../docs/design/system/tokens.json";

const source = { ...tokens, color: dark.color };

function resolve(path: string): string {
  let value: unknown = source;
  for (const key of path.split(".")) {
    if (typeof value !== "object" || value === null || !(key in value)) {
      throw new Error(`Unknown design token: ${path}`);
    }
    value = (value as Record<string, unknown>)[key];
  }
  if (typeof value !== "string")
    throw new Error(`Non-string design token: ${path}`);
  return value.startsWith("{") ? resolve(value.slice(1, -1)) : value;
}

export const colors = {
  canvas: resolve("color.background.canvas"),
  text: resolve("color.text.primary"),
  muted: resolve("color.text.secondary"),
  marker: resolve("color.marker.fresh"),
  selected: resolve("color.selection.indicator"),
  backplate: resolve("color.marker.backplate"),
  cluster: resolve("color.cluster.fill"),
  outline: resolve("color.border.control"),
};

export function applyTokens(): void {
  function visit(value: unknown, path: string[]): void {
    if (typeof value === "string" || typeof value === "number") {
      document.documentElement.style.setProperty(
        `--${path.join("-")}`,
        typeof value === "string" ? resolve(path.join(".")) : String(value),
      );
    } else if (typeof value === "object" && value !== null) {
      for (const [key, child] of Object.entries(value))
        visit(child, [...path, key]);
    }
  }
  for (const name of [
    "color",
    "space",
    "radius",
    "size",
    "typography",
  ] as const) {
    visit(source[name], [name]);
  }
}
