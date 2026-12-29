import { expect, it } from "vitest";
import { compactMarkupText } from "./markup-text";

it("removes the indentation of a text and keeps its line breaks", () => {
  expect(compactMarkupText("<p>\n    One long\n\t  line\n</p>\n")).toBe(
    "<p>\nOne long\nline\n</p>\n",
  );
});

it("keeps scripts, styles, and text that a page shows as it is", () => {
  const kept = [
    '<script lang="ts">\n  const text = `a\n    b`;\n</script>',
    "<pre>\n  one\n    two\n</pre>",
    '<textarea rows="2">\n  a\n</textarea>',
    "<style>\n  p {\n    margin: 0;\n  }\n</style>",
  ];
  expect(compactMarkupText(kept.join("\n  <p>\n    x\n  </p>\n  "))).toBe(
    kept.join("\n<p>\nx\n</p>\n"),
  );
});
