import { describe, expect, it } from "vitest";
import {
  byteLength,
  characterCount,
  countWords,
  fitText,
  limitField,
} from "./text-limit";

/** What the browser gives after a person typed or pasted. */
function field(value: string, caret = value.length): HTMLInputElement {
  const input = {
    value,
    selectionEnd: caret,
    setSelectionRange: (_start: number, end: number) => {
      input.selectionEnd = end;
    },
  };
  return input as unknown as HTMLInputElement;
}

describe("a text with a limit", () => {
  it("counts the bytes that a radio counts", () => {
    expect(byteLength("abc")).toBe(3);
    expect(byteLength("é👍")).toBe(6);
    expect(characterCount("é👍")).toBe(2);
  });

  it("keeps what fits, and takes the end of what was just typed", () => {
    expect(fitText("abcdef", 6, 4)).toEqual({ text: "abcd", caret: 4 });
    // Pasted in the middle: the text after the caret stays.
    expect(fitText("aXYZb", 4, 3)).toEqual({ text: "aXb", caret: 2 });
    // An emoji goes as a whole.
    expect(fitText("ab👍", 4, 5)).toEqual({ text: "ab", caret: 2 });
    expect(fitText("ab", 2, 5)).toEqual({ text: "ab", caret: 2 });
    expect(fitText("ab👍👍", 6, 3, characterCount).text).toBe("ab👍");
  });

  it("lets nothing more into a full field, and keeps the caret", () => {
    const full = field("abXcd", 3);
    expect(limitField(full, "abcd", 4)).toBe("abcd");
    expect(full.selectionEnd).toBe(2);
    expect(limitField(field("abc"), "ab", 4)).toBe("abc");
  });

  it("lets a text from before a lower limit only shrink", () => {
    expect(limitField(field("abcdef"), "abcdefg", 4)).toBe("abcdef");
    expect(limitField(field("abcdefgh"), "abcdefg", 4)).toBe("abcdefg");
  });

  it("says how much is used, and why that is more than what was typed", () => {
    expect(countWords("", 1000).text).toBe("0 of 1,000 characters");
    expect(countWords("👍", 200).text).toContain("count as more than one");
    expect(countWords("👍", 200, characterCount).text).toBe(
      "1 of 200 characters",
    );
    expect(countWords("abcd", 4)).toEqual({
      text: "4 of 4 characters. No more fits.",
      tooLong: false,
    });
    expect(countWords("abcde", 4).tooLong).toBe(true);
  });
});
