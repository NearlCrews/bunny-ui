const encoder = new TextEncoder();
const graphemeSegmenter =
  typeof Intl !== "undefined" && typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
    : null;

/** A radio counts bytes, and many characters need more than one. */
export const byteLength = (text: string): number => encoder.encode(text).length;

/** The server counts whole characters, so an emoji is not two. */
export const characterCount = (text: string): number => Array.from(text).length;

/** Split text into grapheme clusters so compound emoji stay intact when trimmed. */
export function splitGraphemes(text: string): string[] {
  if (!graphemeSegmenter) return Array.from(text);
  return Array.from(
    graphemeSegmenter.segment(text),
    (segment) => segment.segment,
  );
}

/** Normalize pasted line endings and tabs before radio byte validation. */
export function normalizeMessageText(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/\t/g, " ");
}

type Measure = (text: string) => number;

/**
 * What fits of a text that just changed. The end of what was typed or pasted goes, which
 * stands before the caret, and the rest stays.
 */
export function fitText(
  text: string,
  caret: number,
  limit: number,
  measure: Measure = byteLength,
): { text: string; caret: number } {
  const after = text.slice(caret);
  const before = splitGraphemes(text.slice(0, caret));
  let excess = measure(text) - limit;
  while (excess > 0 && before.length) excess -= measure(before.pop() ?? "");
  const kept = before.join("");
  return { text: kept + after, caret: kept.length };
}

/**
 * Read a field that just changed, and let nothing in past the limit. A text that was too
 * long before, because the limit was higher then, can only shrink.
 */
export function limitField(
  field: HTMLInputElement | HTMLTextAreaElement,
  previous: string,
  limit: number,
  measure: Measure = byteLength,
): string {
  const most = Math.max(limit, measure(previous));
  if (measure(field.value) > most) {
    const caret = field.selectionEnd ?? field.value.length;
    const fits = fitText(field.value, caret, most, measure);
    field.value = fits.text;
    field.setSelectionRange(fits.caret, fits.caret);
  }
  return field.value;
}

/** How much of a limited text is used, and what a person can do when it is full. */
export function countWords(
  text: string,
  limit: number,
  measure: Measure = byteLength,
): { text: string; tooLong: boolean } {
  const used = measure(text);
  const number = (value: number): string => value.toLocaleString("en-US");
  const hint =
    used > limit
      ? " Too long. Make it shorter."
      : used === limit
        ? " No more fits."
        : used > characterCount(text)
          ? " Emoji and some letters count as more than one."
          : "";
  return {
    text: `${number(used)} of ${number(limit)} characters${hint && `.${hint}`}`,
    tooLong: used > limit,
  };
}

export type RemainingBytesTone = "quiet" | "warn" | "full";

/** Quiet until past half the byte limit, then shows remaining bytes or full-field explanation. */
export function remainingBytesWords(
  text: string,
  limit: number,
  threshold = Math.floor(limit / 2),
  warnAt = 30,
): { text: string; tone: RemainingBytesTone; tooLong: boolean } {
  const used = byteLength(text);
  if (used < threshold) return { text: "", tone: "quiet", tooLong: false };
  if (used > limit) {
    const over = used - limit;
    return {
      text: `Message is too long. Remove ${over.toLocaleString("en-US")} ${over === 1 ? "byte" : "bytes"}.`,
      tone: "full",
      tooLong: true,
    };
  }
  if (used === limit) {
    return {
      text: "Message is full. Emoji and accented letters use more bytes than plain letters.",
      tone: "full",
      tooLong: false,
    };
  }
  const left = limit - used;
  return {
    text: `${left.toLocaleString("en-US")} ${left === 1 ? "byte" : "bytes"} left`,
    tone: left <= warnAt ? "warn" : "quiet",
    tooLong: false,
  };
}
