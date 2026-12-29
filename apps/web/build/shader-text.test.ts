import { expect, it } from "vitest";
import { compactShaderText } from "./shader-text";

const literal = (lines: string[]) => JSON.stringify(lines.join("\n"));

it("drops comments, blank lines, and indentation from shader literals", () => {
  const shader = literal([
    "#version 300 es",
    "  // Half the width",
    "  // of the line",
    "",
    "  #ifdef PICKING",
    "    color = id;  // Said after code",
    "  #endif",
    "",
  ]);
  expect(compactShaderText(shader)).toBe(
    literal(["#version 300 es", "#ifdef PICKING", "color=id;", "#endif", ""]),
  );
});

it("keeps the spaces that a shader needs", () => {
  const shader = literal([
    "",
    "#define HALF (0.5)",
    "in vec2 a_size;",
    "float x = a - -b;",
    "if (x > 1.0) {",
    "return max( x, HALF );",
    "}",
    "",
  ]);
  expect(compactShaderText(shader)).toBe(
    literal([
      "",
      "#define HALF (0.5)",
      "in vec2 a_size;",
      "float x=a - -b;",
      "if(x>1.0){",
      "return max(x,HALF);",
      "}",
      "",
    ]),
  );
});

it("leaves a comment that continues in another literal", () => {
  const code = String.raw`"\n// shape ".concat(name, "\nfloat size;")`;
  expect(compactShaderText(code)).toBe(code);
});

it("leaves an address in a message", () => {
  const code = literal(["Failed.", "See https://example.org/a", "for help."]);
  expect(compactShaderText(code)).toBe(code);
});
