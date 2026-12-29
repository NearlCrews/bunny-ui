import { readdirSync, realpathSync, statSync } from "node:fs";
import { relative, resolve, sep } from "node:path";
import { gzipSync } from "node:zlib";

/** Resolve one build artifact, and reject a path or link that leaves dist. */
export function resolveArtifact(root, file) {
  const path = realpathSync(resolve(root, file));
  if (!path.startsWith(root + sep))
    throw new Error(`Build artifact escapes dist: ${file}`);
  return path;
}

/**
 * Measure every emitted .js and .mjs file at any depth. Links inside dist count
 * their target once. Every JavaScript file in the manifest must be included.
 */
export function measureEmittedJavaScript(dist, manifest) {
  const root = realpathSync(dist);
  const directories = new Set();
  const sizes = new Map();
  function walk(directory) {
    if (directories.has(directory)) return;
    directories.add(directory);
    for (const name of readdirSync(directory)) {
      const path = resolveArtifact(
        root,
        relative(root, resolve(directory, name)),
      );
      const stat = statSync(path);
      if (stat.isDirectory()) walk(path);
      else if (stat.isFile() && /\.m?js$/.test(name))
        sizes.set(path, stat.size);
    }
  }
  walk(root);
  for (const chunk of Object.values(manifest)) {
    if (typeof chunk?.file !== "string" || !/\.m?js$/.test(chunk.file))
      continue;
    const file = localJavaScriptPath(chunk.file);
    if (!sizes.has(resolveArtifact(root, file)))
      throw new Error(`Manifest JavaScript was not measured: ${file}`);
  }
  let bytes = 0;
  for (const size of sizes.values()) bytes += size;
  const files = [...sizes.keys()]
    .map((path) => relative(root, path).split(sep).join("/"))
    .sort();
  return { files, bytes };
}

export function localJavaScriptPath(value, html = false) {
  if (typeof value !== "string")
    throw new Error("JavaScript artifact path must be a string");
  const path = html && value.startsWith("/") ? value.slice(1) : value;
  if (
    !/^[\w./-]+\.m?js$/.test(path) ||
    path.split("/").some((part) => !part || part === "." || part === "..")
  )
    throw new Error(`Invalid local JavaScript artifact path: ${value}`);
  return path;
}

function modulePreloads(html) {
  const paths = [];
  for (const match of html
    .replace(/<!--[\s\S]*?-->/g, "")
    .matchAll(/<link\b[^>]*>/gi)) {
    const attributes = new Map();
    for (const attribute of match[0].matchAll(
      /\s(rel|href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi,
    ))
      attributes.set(
        attribute[1].toLowerCase(),
        attribute[2] ?? attribute[3] ?? attribute[4],
      );
    if (
      attributes
        .get("rel")
        ?.toLowerCase()
        .split(/\s+/)
        .includes("modulepreload")
    )
      paths.push(localJavaScriptPath(attributes.get("href"), true));
  }
  return paths;
}

function classicScripts(html) {
  const paths = [];
  for (const match of html
    .replace(/<!--[\s\S]*?-->/g, "")
    .matchAll(/<script\b[^>]*>/gi)) {
    const attributes = new Map();
    for (const attribute of match[0].matchAll(
      /\s(src|type)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi,
    ))
      attributes.set(
        attribute[1].toLowerCase(),
        attribute[2] ?? attribute[3] ?? attribute[4],
      );
    const src = attributes.get("src");
    if (!src) continue;
    // The module entry is already in the manifest graph, so counting it here
    // would measure it twice.
    if (attributes.get("type")?.toLowerCase() === "module") continue;
    paths.push(localJavaScriptPath(src, true));
  }
  return paths;
}

export function staticJavaScriptFiles(manifest, entries) {
  if (!manifest || typeof manifest !== "object" || Array.isArray(manifest))
    throw new Error("Invalid Vite build manifest");
  const visited = new Set();
  const files = new Set();
  function visit(key) {
    if (typeof key !== "string" || !Object.hasOwn(manifest, key))
      throw new Error(`Missing static chunk in Vite build manifest: ${key}`);
    if (visited.has(key)) return;
    visited.add(key);
    const chunk = manifest[key];
    if (!chunk || typeof chunk !== "object" || Array.isArray(chunk))
      throw new Error(`Invalid Vite manifest chunk: ${key}`);
    files.add(localJavaScriptPath(chunk.file));
    if (chunk.imports !== undefined && !Array.isArray(chunk.imports))
      throw new Error(`Invalid static imports for Vite manifest chunk: ${key}`);
    for (const imported of chunk.imports ?? []) visit(imported);
  }
  for (const entry of entries) visit(entry);
  return [...files].sort();
}

export function initialJavaScriptFiles(manifest, html) {
  if (manifest?.["index.html"]?.isEntry !== true)
    throw new Error("Missing Vite index.html entry in build manifest");
  const entries = ["index.html"];
  for (const preload of modulePreloads(html)) {
    const registered = Object.entries(manifest).filter(
      ([_key, chunk]) => chunk?.file === preload,
    );
    if (registered.length === 0)
      throw new Error(
        `Modulepreload missing from Vite build manifest: ${preload}`,
      );
    for (const [key] of registered) entries.push(key);
  }
  const files = new Set(staticJavaScriptFiles(manifest, entries));
  for (const classic of classicScripts(html)) files.add(classic);
  return [...files].sort();
}

export function measureInitialJavaScript(manifest, html, readArtifact) {
  const files = initialJavaScriptFiles(manifest, html);
  return measureJavaScriptFiles(files, readArtifact);
}

export function measureJavaScriptFiles(files, readArtifact) {
  let bytes = 0;
  let gzip = 0;
  for (const file of files) {
    let content;
    try {
      content = readArtifact(file);
    } catch (error) {
      throw new Error(`Cannot read initial JavaScript artifact: ${file}`, {
        cause: error,
      });
    }
    bytes += content.byteLength;
    gzip += gzipSync(content).byteLength;
  }
  return { files, bytes, gzip };
}
