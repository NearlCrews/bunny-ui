import assert from "node:assert/strict";
import test from "node:test";
import { checkStyles } from "./check_styles.mjs";

/** A small application that passes every rule. */
function base(extra = {}) {
  return {
    "styles/index.css":
      '@import "./tokens.css";\n@import "./themes/index.css";\n@import "./base.css";\n',
    "styles/tokens.css": ":root {\n  --space-1: 0.25rem;\n}\n",
    "styles/themes/index.css": '@import "./dark.css";\n',
    "styles/themes/dark.css":
      '[data-theme="dark"] {\n  --color-text-primary: #e7ece9;\n  --color-background-surface: #1b2122;\n}\n',
    "styles/base.css":
      "body {\n  color: var(--color-text-primary);\n  background: var(--color-background-surface);\n}\n",
    "main.ts": 'import "./styles/index.css";\n',
    ...extra,
  };
}

function reasons(findings) {
  return findings.map((finding) => finding.reason);
}

test("a clean application passes, and theme files may hold colors", () => {
  assert.deepEqual(checkStyles(base()), []);
});

test("hex, functional, and named colors in a stylesheet are found with their lines", () => {
  const files = base({
    "styles/base.css": [
      "a { color: #fff; }",
      "b { color: rgb(0 0 0); }",
      "c { color: oklch(50% 0.1 200); }",
      "d { color: color-mix(in srgb, white, black); }",
      "e { color: tomato; }",
      "",
    ].join("\n"),
  });
  const findings = checkStyles(files);
  assert.deepEqual(
    findings.map((finding) => finding.line),
    [1, 2, 3, 4, 4, 4, 5],
  );
  for (const text of ["#fff", "rgb(", "oklch(", "color-mix(", "tomato"])
    assert.ok(
      reasons(findings).some((reason) => reason.includes(text)),
      `missing finding for ${text}`,
    );
  assert.ok(findings.every((finding) => finding.path === "styles/base.css"));
});

test("colors in svelte style blocks, style attributes, and presentation attributes are found", () => {
  const files = base({
    "features/Thing.svelte": [
      "<script>",
      '  const tone = "red";',
      "</script>",
      "<!-- color: red -->",
      '<svg><path fill="#fff" stroke="rgb(0 0 0)" color="tomato" /></svg>',
      '<a href="#main">Skip</a>',
      '<p style="color: red">Hi</p>',
      '<p class="text-red">No</p>',
      '<path fill="url(#grad)" />',
      "<style>",
      "  p { background: hsl(0 0% 0%); }",
      "</style>",
      "",
    ].join("\n"),
  });
  const findings = checkStyles(files);
  assert.deepEqual(
    findings.map((finding) => finding.line),
    [5, 5, 5, 7, 11],
  );
  for (const text of ["#fff", "rgb(", "tomato", "red", "hsl("])
    assert.ok(
      reasons(findings).some((reason) => reason.includes(text)),
      `missing finding for ${text}`,
    );
});

test("style directives with a literal color are found", () => {
  const files = base({
    "features/Thing.svelte": '<p style:color="red">Hi</p>\n',
  });
  const findings = checkStyles(files);
  assert.equal(findings.length, 1);
  assert.ok(findings[0].reason.includes("red"));
});

test("colors inside expressions of an attribute are found", () => {
  const forms = [
    "<path fill={on ? '#fff' : 'inherit'} />",
    `<p style={\`color: #fff; top: \${y}px\`}>Hi</p>`,
    `<p style={\`color: \${on ? 'tomato' : 'inherit'}\`}>Hi</p>`,
    "<p style:color={'#fff'}>Hi</p>",
    "<p style:color={on ? 'var(--color-nope)' : ''}>Hi</p>",
    "<p style=\"color: {on ? '#fff' : 'inherit'}\">Hi</p>",
    "<stop stop-color='#fff' />",
  ];
  for (const form of forms) {
    const findings = checkStyles(
      base({ "features/Thing.svelte": `<p>Text</p>\n${form}\n` }),
    );
    assert.deepEqual(
      findings.map((finding) => finding.line),
      [2],
      form,
    );
  }
  const clean = `<p style={\`top: \${red ? a : b}px; color: var(--color-text-primary)\`} class={red}>Hi</p>\n`;
  assert.deepEqual(checkStyles(base({ "features/Thing.svelte": clean })), []);
});

test("colors in scripts are found, and tests may hold them", () => {
  const script =
    '// #fff is white\nconst red = "#main";\nconst fill = "#1b2122";\nconst line = "rgb(0 0 0)";\n';
  const findings = checkStyles(
    base({
      "rendering/paint.ts": script,
      "rendering/paint.test.ts": script,
      "ui/Paint.svelte": `<script>\n${script}</script>\n`,
    }),
  );
  assert.deepEqual(
    findings.map((finding) => `${finding.path}:${finding.line}`),
    [
      "rendering/paint.ts:3",
      "rendering/paint.ts:4",
      "ui/Paint.svelte:4",
      "ui/Paint.svelte:5",
    ],
  );
});

test("a role set outside the theme files and an unused entry stylesheet are found", () => {
  const role = base({
    "styles/base.css": ".x { --color-text-primary: inherit; }\n",
  });
  assert.deepEqual(reasons(checkStyles(role)), [
    "Color role --color-text-primary is set outside the theme files.",
  ]);
  assert.deepEqual(reasons(checkStyles(base({ "main.ts": "start();\n" }))), [
    "main.ts does not import styles/index.css.",
  ]);
});

test("keywords and system colors pass", () => {
  const files = base({
    "styles/base.css": [
      "a { color: transparent; }",
      "b { color: currentColor; }",
      "c { background: none; }",
      "d { color: inherit; }",
      "e { color: CanvasText; background: Canvas; }",
      "f { color: ButtonText; background: Highlight; }",
      "g { color: GrayText; }",
      "h { color: LinkText; }",
      "",
    ].join("\n"),
  });
  assert.deepEqual(checkStyles(files), []);
});

test("identifiers, comments, strings, and URLs that contain color words pass", () => {
  const files = base({
    "styles/base.css": [
      "/* #fff red rgb(0 0 0) */",
      ".red-button { color: var(--color-text-primary); }",
      "#fff { color: var(--color-text-primary); }",
      "a:hover { color: var(--color-text-primary); }",
      '.x { content: "red"; }',
      '.y { background: url("data:image/svg+xml,#fff"); }',
      '.z { font-family: "Red Hat", sans-serif; }',
      ".w { --color-red-flag: var(--color-text-primary); }",
      ".v { grid-template-columns: [red-line] 1fr; }",
      ".u { animation-name: fade-red; }",
      "",
    ].join("\n"),
    "features/Thing.svelte":
      '<a href="#main">Skip</a>\n<p class="text-red">No</p>\n',
  });
  assert.deepEqual(checkStyles(files), []);
});

test("palette names are found in any file", () => {
  const files = base({
    "shared/tokens.ts": 'const name = "--palette-ink-900";\n',
    "styles/base.css": ".x { --palette-x: 1px; }\n",
    "features/Thing.svelte": "<p>--palette-jade-400</p>\n",
  });
  const findings = checkStyles(files);
  assert.equal(findings.length, 3);
  assert.ok(
    findings.every((finding) => finding.reason.includes("Palette name")),
  );
});

test("prefers-color-scheme is refused in stylesheets but not in scripts", () => {
  const files = base({
    "styles/base.css":
      "@media (prefers-color-scheme: dark) {\n  a { color: var(--color-text-primary); }\n}\n",
    "features/Thing.svelte":
      "<style>\n@media (prefers-color-scheme: light) { p { color: var(--color-text-primary); } }\n</style>\n",
    "shared/theme.ts":
      'const light = matchMedia("(prefers-color-scheme: light)").matches;\n',
  });
  const findings = checkStyles(files);
  assert.deepEqual(
    findings.map((finding) => finding.path),
    ["features/Thing.svelte", "styles/base.css"],
  );
  assert.ok(findings.every((finding) => finding.reason.includes("data-theme")));
});

test("the line limit applies to hand-written stylesheets only", () => {
  const lines = (count) =>
    `${Array.from({ length: count }, (_, index) => `/* line ${index} */`).join("\n")}\n`;
  const atLimit = base({
    "styles/index.css":
      '@import "./tokens.css";\n@import "./themes/index.css";\n@import "./base.css";\n@import "./long.css";\n',
    "styles/long.css": lines(300),
  });
  assert.deepEqual(checkStyles(atLimit), []);
  const overLimit = base({
    "styles/index.css":
      '@import "./tokens.css";\n@import "./themes/index.css";\n@import "./base.css";\n@import "./long.css";\n',
    "styles/long.css": lines(301),
    "styles/tokens.css": lines(400),
    "styles/themes/dark.css":
      '[data-theme="dark"] {\n  --color-text-primary: #e7ece9;\n  --color-background-surface: #1b2122;\n}\n' +
      lines(400),
  });
  const findings = checkStyles(overLimit);
  assert.equal(findings.length, 1);
  assert.equal(findings[0].path, "styles/long.css");
  assert.ok(findings[0].reason.includes("301"));
});

test("unimported, missing, and duplicate stylesheet imports are found", () => {
  const unimported = base({ "styles/extra.css": "a { color: inherit; }\n" });
  assert.deepEqual(reasons(checkStyles(unimported)), [
    "Stylesheet is not imported by styles/index.css.",
  ]);
  const missing = base({
    "styles/index.css":
      '@import "./tokens.css";\n@import "./themes/index.css";\n@import "./base.css";\n@import "./gone.css";\n',
  });
  assert.deepEqual(reasons(checkStyles(missing)), [
    "Import of a missing file: ./gone.css.",
  ]);
  const duplicate = base({
    "styles/index.css":
      '@import "./tokens.css";\n@import "./themes/index.css";\n@import "./base.css";\n@import "./base.css";\n',
  });
  assert.deepEqual(reasons(checkStyles(duplicate)), [
    "Duplicate import of styles/base.css.",
  ]);
});

test("a missing styles/index.css is reported", () => {
  const files = base();
  delete files["styles/index.css"];
  const findings = checkStyles(files);
  assert.ok(
    findings.some(
      (finding) =>
        finding.path === "styles/index.css" &&
        finding.reason.includes("missing"),
    ),
  );
});

test("stylesheet imports in components are refused except the two agreed ones", () => {
  const files = base({
    "features/Thing.svelte":
      '<script>\nimport "./thing.css";\n</script>\n<style>\n@import "./other.css";\n</style>\n',
    "features/thing.ts": 'import "./thing.css";\n',
    "rendering/map.ts": 'import "maplibre-gl/dist/maplibre-gl.css";\n',
    "main.ts": 'import "./styles/index.css";\nimport "./styles/base.css";\n',
  });
  const findings = checkStyles(files);
  assert.deepEqual(
    findings.map((finding) => `${finding.path}:${finding.line}`),
    [
      "features/Thing.svelte:2",
      "features/Thing.svelte:5",
      "features/thing.ts:1",
      "main.ts:2",
    ],
  );
});

test("undefined color roles fail even with a fallback, and other variables need a definition or a fallback", () => {
  const files = base({
    "styles/base.css": [
      "a { color: var(--color-nope); }",
      "b { color: var(--color-nope, currentColor); }",
      "c { width: var(--space-missing); }",
      "d { width: var(--space-missing, 1rem); }",
      "e { --row-height: 2rem; height: var(--row-height); }",
      "",
    ].join("\n"),
  });
  const findings = checkStyles(files);
  assert.deepEqual(
    findings.map((finding) => finding.line),
    [1, 2, 3],
  );
  assert.ok(findings[0].reason.includes("--color-nope"));
  assert.ok(findings[2].reason.includes("--space-missing"));
});

test("findings carry the path, the line, and a plain reason", () => {
  const files = base({
    "styles/base.css":
      "a {\n  color: var(--color-text-primary);\n  background: #123456;\n}\n",
  });
  const findings = checkStyles(files);
  assert.deepEqual(findings, [
    {
      path: "styles/base.css",
      line: 3,
      reason: 'Hand-written color "#123456". Use a role from the theme files.',
    },
  ]);
});
