import type { RendererColors } from "./colors";
import type { MarkerState } from "./scene";

function drawing(width: number, height: number) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Marker drawing is unavailable.");
  return { context, image: () => context.getImageData(0, 0, width, height) };
}

const states: Record<
  MarkerState,
  { fill: keyof RendererColors; size: number }
> = {
  own: { fill: "own", size: 16 },
  look: { fill: "look", size: 19 },
  fresh: { fill: "fresh", size: 14 },
  old: { fill: "backplate", size: 13 },
};

/** A circle is Meshtastic, a diamond is MeshCore, and the color says how it is. */
export function nodeGlyph(
  colors: RendererColors,
  protocol: string,
  state: MarkerState,
  selected: boolean,
): ImageData {
  const { context: c, image } = drawing(64, 64);
  const { fill, size } = states[state];
  const shape = (grow: number): void => {
    c.beginPath();
    if (protocol === "meshtastic") {
      c.arc(32, 32, size + grow, 0, Math.PI * 2);
      return;
    }
    // A diamond needs longer half axes to look as large as the circle.
    const half = size * 1.25 + grow * 1.4;
    c.moveTo(32, 32 - half);
    c.lineTo(32 + half, 32);
    c.lineTo(32, 32 + half);
    c.lineTo(32 - half, 32);
    c.closePath();
  };
  c.fillStyle = colors.backplate;
  if (selected) {
    c.beginPath();
    c.arc(32, 32, 31, 0, Math.PI * 2);
  } else shape(5);
  c.fill();
  if (selected) {
    c.strokeStyle = colors.selected;
    c.lineWidth = 4;
    c.beginPath();
    c.arc(32, 32, 28, 0, Math.PI * 2);
    c.stroke();
  }
  c.fillStyle = colors[fill];
  shape(state === "old" ? -2 : 0);
  c.fill();
  if (state === "old") {
    c.strokeStyle = colors.stale;
    c.lineWidth = 4;
    c.stroke();
  } else if (state === "look") {
    // Amber alone is too pale on a light map.
    c.strokeStyle = colors.ring;
    c.lineWidth = 4;
    c.stroke();
    c.fillStyle = colors.mark;
    c.font = "bold 28px sans-serif";
    c.textAlign = "center";
    c.textBaseline = "middle";
    c.fillText("!", 32, 33);
  }
  return image();
}

/** The width on the screen of a group with this many radios. */
export const clusterSize = (total: number): number =>
  26 + 6 * Math.min(4, Math.floor(Math.log10(Math.max(1, total)) * 2));

export function clusterGlyph(colors: RendererColors, total: number): ImageData {
  const size = clusterSize(total) * 2;
  const { context: c, image } = drawing(size + 8, size + 8);
  const middle = size / 2 + 4;
  c.fillStyle = colors.backplate;
  c.beginPath();
  c.arc(middle, middle, middle, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = colors.cluster;
  c.strokeStyle = colors.clusterBorder;
  c.lineWidth = 4;
  c.beginPath();
  c.arc(middle, middle, size / 2 - 2, 0, Math.PI * 2);
  c.fill();
  c.stroke();
  c.fillStyle = colors.clusterText;
  c.textAlign = "center";
  c.textBaseline = "middle";
  c.font = `bold ${total > 999 ? 22 : 26}px sans-serif`;
  c.fillText(String(total), middle, middle + 2);
  return image();
}
