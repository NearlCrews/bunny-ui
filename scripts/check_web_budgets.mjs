import { readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { resolve } from "node:path";
import { gzipSync } from "node:zlib";
import {
  measureEmittedJavaScript,
  measureInitialJavaScript,
  measureJavaScriptFiles,
  resolveArtifact,
  staticJavaScriptFiles,
} from "./web_budget_graph.mjs";

const dist = realpathSync(resolve("apps/web/dist"));
const directory = resolve(dist, "assets");
const files = readdirSync(directory);
const manifest = JSON.parse(
  readFileSync(resolve(dist, ".vite/manifest.json"), "utf8"),
);
const html = readFileSync(resolve(dist, "index.html"), "utf8");
const readArtifact = (file) => {
  const path = resolveArtifact(dist, file);
  if (!statSync(path).isFile())
    throw new Error(`Invalid local JavaScript artifact: ${file}`);
  return readFileSync(path);
};
const initial = measureInitialJavaScript(manifest, html, readArtifact);
if (initial.bytes > 224_000 || initial.gzip > 80_000)
  throw new Error(
    `Initial application JavaScript exceeds its byte budget: ${initial.bytes}/224000 bytes, ${initial.gzip}/80000 gzip bytes`,
  );
console.log(
  `Initial application JavaScript: ${initial.bytes} bytes, ${initial.gzip} gzip bytes across ${initial.files.length} static artifacts`,
);
const detailPages = [
  "PlacePage",
  "RequestsPage",
  "KeyPage",
  "OtherIds",
  "RadioDetails",
  "LinkDetails",
  "PacketPage",
  "TraceHistory",
  "ReportedConnections",
];
const lazyPages = [
  ...detailPages.map((page) => [
    page,
    `src/features/mesh/radio/${page}.svelte`,
  ]),
  ["Fleet", "src/features/fleet/Fleet.svelte"],
  ["Radio name", "src/features/fleet/OwnerPage.svelte"],
];
for (const [page, key] of lazyPages) {
  if (!manifest[key]?.isDynamicEntry)
    throw new Error(`${page} must remain a lazy feature`);
  if (initial.files.includes(manifest[key].file))
    throw new Error(`${page} must stay out of the initial application`);
  const details = measureJavaScriptFiles(
    staticJavaScriptFiles(manifest, [key]).filter(
      (file) => !initial.files.includes(file),
    ),
    readArtifact,
  );
  if (details.bytes > 50_000 || details.gzip > 16_000)
    throw new Error(
      `${page} exceeds its feature budget: ${details.bytes}/50000 bytes, ${details.gzip}/16000 gzip bytes`,
    );
  console.log(
    `Lazy ${page}: ${details.bytes} bytes, ${details.gzip} gzip bytes beyond the initial application.`,
  );
}
const checks = [
  {
    name: "lazy map",
    pattern: /^map-.*\.js$/,
    bytes: 1_100_000,
    gzip: 300_000,
  },
  {
    name: "lazy topology",
    pattern: /^topology-.*\.js$/,
    bytes: 500_000,
    gzip: 140_000,
  },
  {
    name: "map worker",
    pattern: /^maplibre-gl-worker-.*\.js$/,
    bytes: 600_000,
  },
];
for (const check of checks) {
  const found = files.filter((file) => check.pattern.test(file));
  if (found.length !== 1)
    throw new Error(
      `Expected one ${check.name} artifact, found ${found.length}`,
    );
  const file = found[0];
  if (!file) throw new Error(`Missing ${check.name}`);
  const content = readFileSync(resolve(directory, file));
  const compressed = gzipSync(content).byteLength;
  if (
    content.byteLength > check.bytes ||
    (check.gzip && compressed > check.gzip)
  )
    throw new Error(
      `${check.name} exceeds its documented milestone 2 byte budget`,
    );
  console.log(
    `${check.name}: ${content.byteLength} bytes, ${compressed} gzip bytes`,
  );
}
const { bytes: total } = measureEmittedJavaScript(dist, manifest);
if (total > 2_880_000)
  throw new Error(
    "Built JavaScript exceeds 2,880,000 bytes across shell, lazy views, and workers",
  );
console.log(`Total built JavaScript: ${total} bytes; budgets passed.`);
