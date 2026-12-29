import assert from "node:assert/strict";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  initialJavaScriptFiles,
  measureEmittedJavaScript,
  measureInitialJavaScript,
  measureJavaScriptFiles,
  staticJavaScriptFiles,
} from "./web_budget_graph.mjs";

function fixture() {
  return {
    "index.html": {
      isEntry: true,
      file: "assets/index.js",
      imports: ["shared", "other"],
      dynamicImports: ["sources", "map"],
    },
    shared: { file: "assets/shared.js", imports: ["cycle"] },
    cycle: { file: "assets/cycle.js", imports: ["shared"] },
    other: { file: "assets/other.js", imports: ["shared"] },
    sources: { file: "assets/Sources.js", imports: ["source-only"] },
    "source-only": { file: "assets/source-only.js" },
    map: { file: "assets/map.js" },
    preload: { file: "assets/preload.js", imports: ["shared"] },
  };
}

test("static closure deduplicates shared imports and cycles, excluding dynamic sources", () => {
  const manifest = fixture();
  // A missing dynamic graph is irrelevant to the initial static closure.
  delete manifest.sources;
  assert.deepEqual(initialJavaScriptFiles(manifest, ""), [
    "assets/cycle.js",
    "assets/index.js",
    "assets/other.js",
    "assets/shared.js",
  ]);
});

test("feature budgets include their static dependencies beyond the already loaded initial graph", () => {
  const manifest = fixture();
  manifest.sources.imports.push("shared");
  manifest.sources.dynamicImports = ["map"];
  const initial = new Set(initialJavaScriptFiles(manifest, ""));
  const extra = staticJavaScriptFiles(manifest, ["sources"]).filter(
    (file) => !initial.has(file),
  );
  assert.deepEqual(extra, ["assets/Sources.js", "assets/source-only.js"]);
  const sizes = new Map(
    extra.map((file, index) => [file, Buffer.alloc((index + 1) * 120, "x")]),
  );
  const result = measureJavaScriptFiles(extra, (file) => sizes.get(file));
  assert.equal(result.bytes, 360);
  assert.equal(result.files.length, 2);
  assert.throws(
    () => staticJavaScriptFiles(manifest, ["missing-feature"]),
    /Missing static chunk/,
  );
});

test("HTML modulepreloads include their static closure and deduplicate the entry graph", () => {
  const manifest = fixture();
  manifest.preload.imports.push("preload-child");
  manifest["preload-child"] = { file: "assets/preload-child.js" };
  const html = `
    <!-- <link rel="modulepreload" href="/ignored-comment.js"> -->
    <link href='/assets/preload.js' crossorigin rel='modulepreload'>
    <LINK REL="modulepreload" HREF="/assets/shared.js">
    <link rel="stylesheet" href="/assets/style.css">
  `;
  assert.deepEqual(initialJavaScriptFiles(manifest, html), [
    "assets/cycle.js",
    "assets/index.js",
    "assets/other.js",
    "assets/preload-child.js",
    "assets/preload.js",
    "assets/shared.js",
  ]);
});

test("a classic script of index.html counts toward the initial JavaScript", () => {
  const html =
    '<script>/* inline */</script><script src="/assets/theme.js"></script>';
  assert.deepEqual(initialJavaScriptFiles(fixture(), html), [
    "assets/cycle.js",
    "assets/index.js",
    "assets/other.js",
    "assets/shared.js",
    "assets/theme.js",
  ]);
  const measured = measureInitialJavaScript(fixture(), html, (file) =>
    file === "assets/theme.js" ? Buffer.alloc(40, "t") : Buffer.alloc(10, "x"),
  );
  assert.ok(measured.files.includes("assets/theme.js"));
  assert.equal(measured.bytes, 4 * 10 + 40);
});

test("the module entry script is not counted twice", () => {
  const html = '<script type="module" src="/assets/index.js"></script>';
  const files = initialJavaScriptFiles(fixture(), html);
  assert.deepEqual(files, [
    "assets/cycle.js",
    "assets/index.js",
    "assets/other.js",
    "assets/shared.js",
  ]);
  assert.equal(files.filter((file) => file === "assets/index.js").length, 1);
});

test("a classic script outside dist is refused", () => {
  for (const src of [
    "../outside.js",
    "https://example.invalid/theme.js",
    "//remote.example/theme.js",
    "/assets/../outside.js",
  ]) {
    assert.throws(
      () => initialJavaScriptFiles(fixture(), `<script src="${src}"></script>`),
      /Invalid local JavaScript/,
    );
  }
});

test("missing entry, static keys, and unregistered HTML preloads fail clearly", () => {
  assert.throws(
    () => initialJavaScriptFiles({}, ""),
    /Missing Vite index.html entry/,
  );
  const manifest = fixture();
  manifest.shared.imports.push("missing-static");
  assert.throws(
    () => initialJavaScriptFiles(manifest, ""),
    /Missing static chunk.*missing-static/,
  );
  assert.throws(
    () =>
      initialJavaScriptFiles(
        fixture(),
        '<link rel="modulepreload" href="/absent.js">',
      ),
    /Modulepreload missing.*absent.js/,
  );
});

test("invalid local paths and malformed static imports fail before reading artifacts", () => {
  for (const path of [
    "../outside.js",
    "/absolute.js",
    "assets/../outside.js",
    "assets//empty.js",
    "assets/./current.js",
    "https://example.invalid/remote.js",
    "assets/encoded%2fpath.js",
    "assets/query.js?extra=1",
    "assets/fragment.js#extra",
    "assets\\windows.js",
    "assets/style.css",
  ]) {
    const manifest = fixture();
    manifest.shared.file = path;
    assert.throws(
      () => initialJavaScriptFiles(manifest, ""),
      /Invalid local JavaScript/,
    );
  }
  assert.throws(
    () =>
      initialJavaScriptFiles(
        fixture(),
        '<link rel="modulepreload" href="//remote/a.js">',
      ),
    /Invalid local JavaScript/,
  );
  assert.throws(
    () =>
      initialJavaScriptFiles(
        { "index.html": { isEntry: true, file: "a.js", imports: "a" } },
        "",
      ),
    /Invalid static imports/,
  );
});

/** Give each check a build directory beside files that are not part of it. */
function withBuild(check) {
  const parent = mkdtempSync(join(tmpdir(), "bunny-ui-dist-"));
  try {
    const dist = join(parent, "dist");
    mkdirSync(join(dist, "assets/workers/deep"), { recursive: true });
    mkdirSync(join(parent, "dist-other"));
    writeFileSync(join(parent, "dist-other/outside.js"), "o".repeat(500));
    writeFileSync(join(dist, "root.js"), "a".repeat(1));
    writeFileSync(join(dist, "assets/index.js"), "b".repeat(20));
    writeFileSync(join(dist, "assets/chunk.mjs"), "c".repeat(300));
    writeFileSync(join(dist, "assets/workers/deep/worker.js"), "d".repeat(4e3));
    writeFileSync(join(dist, "assets/workers/task.mjs"), "e".repeat(5e4));
    writeFileSync(join(dist, "assets/style.css"), "f".repeat(6e5));
    writeFileSync(join(dist, "assets/index.js.map"), "g".repeat(7e5));
    check(dist, parent);
  } finally {
    rmSync(parent, { recursive: true, force: true });
  }
}

test("emitted totals count every JS and MJS artifact at any depth", () => {
  withBuild((dist) => {
    const manifest = {
      "index.html": { isEntry: true, file: "assets/index.js" },
      chunk: { file: "assets/chunk.mjs" },
      style: { file: "assets/style.css" },
    };
    assert.deepEqual(measureEmittedJavaScript(dist, manifest), {
      files: [
        "assets/chunk.mjs",
        "assets/index.js",
        "assets/workers/deep/worker.js",
        "assets/workers/task.mjs",
        "root.js",
      ],
      bytes: 54_321,
    });
  });
});

test("emitted totals follow internal links once and reject links that leave dist", () => {
  withBuild((dist, parent) => {
    symlinkSync(join(dist, "assets"), join(dist, "assets/workers/loop"));
    assert.equal(measureEmittedJavaScript(dist, {}).bytes, 54_321);
    // The sibling shares the dist name prefix, so a prefix check alone passes.
    for (const target of ["dist-other/outside.js", "dist-other"]) {
      const link = join(dist, "assets/linked.js");
      symlinkSync(join(parent, target), link);
      assert.throws(
        () => measureEmittedJavaScript(dist, {}),
        /escapes dist: assets\/linked\.js/,
      );
      unlinkSync(link);
    }
  });
});

test("emitted totals reject manifest JavaScript that is missing or outside dist", () => {
  withBuild((dist) => {
    assert.throws(() =>
      measureEmittedJavaScript(dist, { lost: { file: "assets/lost.mjs" } }),
    );
    assert.throws(
      () =>
        measureEmittedJavaScript(dist, {
          outside: { file: "../dist-other/outside.js" },
        }),
      /Invalid local JavaScript/,
    );
    mkdirSync(join(dist, "assets/folder.js"));
    assert.throws(
      () =>
        measureEmittedJavaScript(dist, {
          folder: { file: "assets/folder.js" },
        }),
      /was not measured: assets\/folder\.js/,
    );
  });
});

test("actual file totals sum separate gzip responses and report missing initial files", () => {
  const directory = mkdtempSync(join(tmpdir(), "bunny-ui-budget-"));
  try {
    writeFileSync(join(directory, "entry.js"), "a".repeat(100));
    writeFileSync(join(directory, "shared.js"), "b".repeat(200));
    writeFileSync(join(directory, "lazy.js"), "c".repeat(1000));
    const manifest = {
      "index.html": {
        isEntry: true,
        file: "entry.js",
        imports: ["shared"],
        dynamicImports: ["lazy"],
      },
      shared: { file: "shared.js" },
      lazy: { file: "lazy.js" },
    };
    const measured = measureInitialJavaScript(manifest, "", (file) =>
      readFileSync(join(directory, file)),
    );
    assert.deepEqual(measured, {
      files: ["entry.js", "shared.js"],
      bytes: 300,
      gzip: 48,
    });
    rmSync(join(directory, "shared.js"));
    assert.throws(
      () =>
        measureInitialJavaScript(manifest, "", (file) =>
          readFileSync(join(directory, file)),
        ),
      /Cannot read initial JavaScript artifact: shared.js/,
    );
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
