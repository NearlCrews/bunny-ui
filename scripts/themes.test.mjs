import assert from "node:assert/strict";
import {
  cpSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import vm from "node:vm";
import { contrast, differences, generate } from "./themes.mjs";

const REPO = resolve(import.meta.dirname, "..");
const DESIGN = "docs/design/system";

/** Give each test its own copy of the design files. */
function withCopy(run) {
  const root = mkdtempSync(join(tmpdir(), "bunny-ui-themes-"));
  try {
    cpSync(join(REPO, DESIGN), join(root, DESIGN), { recursive: true });
    run(root);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

function editTheme(root, id, change) {
  const path = join(root, DESIGN, "themes", `${id}.json`);
  const values = JSON.parse(readFileSync(path, "utf8"));
  change(values);
  writeFileSync(path, JSON.stringify(values, null, 2));
}

/** A third theme is one JSON file and one line in the list. */
function addDusk(root) {
  const dark = JSON.parse(
    readFileSync(join(root, DESIGN, "themes/dark.json"), "utf8"),
  );
  const tokens = JSON.parse(
    readFileSync(join(root, DESIGN, "tokens.json"), "utf8"),
  );
  // An own palette replaces a whole family, so keep the other shades.
  dark.palette = { neutral: { ...tokens.palette.neutral, 900: "#000000" } };
  writeFileSync(
    join(root, DESIGN, "themes/dusk.json"),
    JSON.stringify(dark, null, 2),
  );
  const listPath = join(root, DESIGN, "themes/index.json");
  const list = JSON.parse(readFileSync(listPath, "utf8"));
  list.push({ id: "dusk", label: "Dusk", scheme: "dark" });
  writeFileSync(listPath, JSON.stringify(list, null, 2));
}

function writeAll(root, files) {
  for (const [path, content] of Object.entries(files)) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), content);
  }
}

test("the repository's generated files are current", () => {
  const files = generate(REPO);
  assert.deepEqual(differences(REPO, files), []);
});

test("a third theme is generated, listed, and measured from one file and one list line", () => {
  withCopy((root) => {
    addDusk(root);
    const files = generate(root);
    const dusk = files["apps/web/src/styles/themes/dusk.css"];
    assert.ok(dusk.includes('[data-theme="dusk"]'));
    assert.ok(dusk.includes("--color-background-canvas: #000000;"));
    assert.ok(dusk.includes("--color-text-primary: #e7ece9;"));
    assert.ok(
      files["apps/web/src/styles/themes/index.css"].includes(
        '@import "./dusk.css";',
      ),
    );
    assert.ok(
      files["apps/web/src/shared/theme-list.ts"].includes(
        '{ id: "dusk", label: "Dusk", scheme: "dark" }',
      ),
    );
    assert.ok(files["apps/web/public/assets/theme.js"].includes('"dusk"'));
    const page = files[`${DESIGN}/contrast.md`];
    assert.ok(page.includes("| Pair | Light | Dark | Dusk | Minimum |"));
    const row = page
      .split("\n")
      .find((line) => line.startsWith("| Primary text |"));
    assert.equal(row.split(":1 on ").length - 1, 3);
    writeAll(root, files);
    assert.deepEqual(differences(root, files), []);
  });
});

test("a missing role is refused with the theme and role names", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      delete values.color.text.primary;
    });
    assert.throws(
      () => generate(root),
      /Theme dusk must have the roles of light\. Missing: color\.text\.primary/,
    );
  });
});

test("an extra role is refused with the theme and role names", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      values.color.extra = "#000000";
    });
    assert.throws(
      () => generate(root),
      /Theme dusk must have the roles of light\..*Extra: color\.extra/,
    );
  });
});

test("a pair below its minimum is refused with the theme and pair names", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      values.color.text.primary = "{palette.neutral.850}";
    });
    assert.throws(() => generate(root), /Contrast is too low/);
    assert.throws(() => generate(root), /dusk: Primary text on /);
  });
});

test("an unknown alias is refused with the theme, the role, and the alias", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      values.color.text.primary = "{palette.nope.1}";
    });
    assert.throws(
      () => generate(root),
      /Theme dusk, role color\.text\.primary: Unknown token: palette\.nope\.1/,
    );
  });
});

test("a cyclic alias is refused with the role name", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      values.color.text.primary = "{color.text.secondary}";
      values.color.text.secondary = "{color.text.primary}";
    });
    assert.throws(
      () => generate(root),
      /Cyclic token alias: color\.text\.(primary|secondary)/,
    );
  });
});

test("an unknown group is refused with the theme and group names", () => {
  withCopy((root) => {
    addDusk(root);
    editTheme(root, "dusk", (values) => {
      values.bogus = {};
    });
    assert.throws(() => generate(root), /Theme dusk has unknown groups: bogus/);
  });
});

test("differences finds a changed, a missing, and a left over file", () => {
  withCopy((root) => {
    const files = generate(root);
    writeAll(root, files);
    assert.deepEqual(differences(root, files), []);
    const tokens = join(root, "apps/web/src/styles/tokens.css");
    writeFileSync(tokens, `${readFileSync(tokens, "utf8")}\n`);
    unlinkSync(join(root, "apps/web/src/styles/themes/light.css"));
    writeFileSync(
      join(root, "apps/web/src/styles/themes/extra.css"),
      "/* left over */\n",
    );
    const found = differences(root, files);
    assert.equal(found.length, 3);
    assert.ok(found.includes("apps/web/src/styles/tokens.css"));
    assert.ok(found.includes("apps/web/src/styles/themes/light.css"));
    assert.ok(found.includes("apps/web/src/styles/themes/extra.css"));
  });
});

test("contrast matches the known values", () => {
  assert.equal(contrast("#000000", "#ffffff"), 21);
  // Primary text on surface, from docs/design/system/verification.md.
  assert.equal(Math.floor(contrast("#e7ece9", "#1b2122") * 100) / 100, 13.65);
  assert.throws(() => contrast("red", "#ffffff"), /opaque hex color/);
});

/** Run the generated first-paint script with stubbed browser objects. */
function firstPaint(
  code,
  { stored = null, deviceLight = false, refused = false },
) {
  const dataset = {};
  const sandbox = {
    document: { documentElement: { dataset } },
    localStorage: {
      getItem: () => {
        if (refused) throw new Error("storage refused");
        return stored;
      },
    },
    matchMedia: () => ({ matches: deviceLight }),
  };
  vm.runInNewContext(code, sandbox);
  return dataset.theme;
}

test("theme.js picks the stored theme over the device", () => {
  const code = generate(REPO)["apps/web/public/assets/theme.js"];
  assert.equal(firstPaint(code, { stored: "light" }), "light");
  assert.equal(firstPaint(code, { stored: "dark", deviceLight: true }), "dark");
});

test("theme.js follows the device when nothing is stored", () => {
  const code = generate(REPO)["apps/web/public/assets/theme.js"];
  assert.equal(firstPaint(code, { deviceLight: true }), "light");
  assert.equal(firstPaint(code, { deviceLight: false }), "dark");
});

test("theme.js ignores an unknown stored value", () => {
  const code = generate(REPO)["apps/web/public/assets/theme.js"];
  assert.equal(
    firstPaint(code, { stored: "neon", deviceLight: true }),
    "light",
  );
  assert.equal(firstPaint(code, { stored: "neon" }), "dark");
});

test("theme.js survives a storage that throws", () => {
  const code = generate(REPO)["apps/web/public/assets/theme.js"];
  assert.equal(firstPaint(code, { refused: true, deviceLight: true }), "light");
  assert.equal(firstPaint(code, { refused: true }), "dark");
});

test("theme.js accepts a third theme once it is in the list", () => {
  withCopy((root) => {
    addDusk(root);
    const code = generate(root)["apps/web/public/assets/theme.js"];
    assert.equal(firstPaint(code, { stored: "dusk" }), "dusk");
  });
});
