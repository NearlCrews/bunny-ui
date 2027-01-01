import { describe, expect, it } from "vitest";
import {
  byteLength,
  characterCount,
  countWords,
  fitText,
  limitField,
  normalizeMessageText,
  remainingBytesWords,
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

  it("keeps compound ZWJ, flag, and skin-tone emoji intact at byte limit", () => {
    const family = "👨‍👩‍👧‍👦"; // 25 UTF-8 bytes
    const flag = "🇺🇸"; // 8 UTF-8 bytes
    const skinTone = "👍🏽"; // 8 UTF-8 bytes

    expect(byteLength(family)).toBe(25);
    expect(fitText(`ab${family}`, 2 + family.length, 20)).toEqual({
      text: "ab",
      caret: 2,
    });
    expect(fitText(`ab${flag}`, 2 + flag.length, 9)).toEqual({
      text: "ab",
      caret: 2,
    });
    expect(fitText(`ab${flag}`, 2 + flag.length, 10)).toEqual({
      text: `ab${flag}`,
      caret: 2 + flag.length,
    });
    expect(fitText(`a${skinTone}`, 1 + skinTone.length, 5)).toEqual({
      text: "a",
      caret: 1,
    });
  });

  it("normalizes CRLF, CR, and tabs", () => {
    expect(normalizeMessageText("one\r\ntwo\rthree\tfour")).toBe(
      "one\ntwo\nthree four",
    );
    expect(normalizeMessageText("plain\nline")).toBe("plain\nline");
  });

  it("stays quiet below half limit, shows bytes left past half, and explains at limit", () => {
    expect(remainingBytesWords("a".repeat(99), 200)).toEqual({
      text: "",
      tone: "quiet",
      tooLong: false,
    });
    expect(remainingBytesWords("a".repeat(100), 200)).toEqual({
      text: "100 bytes left",
      tone: "quiet",
      tooLong: false,
    });
    expect(remainingBytesWords("a".repeat(170), 200)).toEqual({
      text: "30 bytes left",
      tone: "warn",
      tooLong: false,
    });
    expect(remainingBytesWords("a".repeat(199), 200)).toEqual({
      text: "1 byte left",
      tone: "warn",
      tooLong: false,
    });
    expect(remainingBytesWords("a".repeat(200), 200)).toEqual({
      text: "Message is full. Emoji and accented letters use more bytes than plain letters.",
      tone: "full",
      tooLong: false,
    });
    expect(remainingBytesWords("a".repeat(201), 200)).toEqual({
      text: "Message is too long. Remove 1 byte.",
      tone: "full",
      tooLong: true,
    });
    expect(remainingBytesWords("a".repeat(204), 200)).toEqual({
      text: "Message is too long. Remove 4 bytes.",
      tone: "full",
      tooLong: true,
    });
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
