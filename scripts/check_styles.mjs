import { readdirSync, readFileSync } from "node:fs";
import { join, posix, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const INDEX = "styles/index.css";
const THEME_DIR = "styles/themes/";
const DARK = "styles/themes/dark.css";
const TOKENS = "styles/tokens.css";
const LINE_LIMIT = 300;

const COLOR_FUNCTIONS = [
  "rgb",
  "rgba",
  "hsl",
  "hsla",
  "hwb",
  "lab",
  "lch",
  "oklab",
  "oklch",
  "color",
  "color-mix",
];

const NAMED_COLORS = [
  "aliceblue",
  "antiquewhite",
  "aqua",
  "aquamarine",
  "azure",
  "beige",
  "bisque",
  "black",
  "blanchedalmond",
  "blue",
  "blueviolet",
  "brown",
  "burlywood",
  "cadetblue",
  "chartreuse",
  "chocolate",
  "coral",
  "cornflowerblue",
  "cornsilk",
  "crimson",
  "cyan",
  "darkblue",
  "darkcyan",
  "darkgoldenrod",
  "darkgray",
  "darkgreen",
  "darkgrey",
  "darkkhaki",
  "darkmagenta",
  "darkolivegreen",
  "darkorange",
  "darkorchid",
  "darkred",
  "darksalmon",
  "darkseagreen",
  "darkslateblue",
  "darkslategray",
  "darkslategrey",
  "darkturquoise",
  "darkviolet",
  "deeppink",
  "deepskyblue",
  "dimgray",
  "dimgrey",
  "dodgerblue",
  "firebrick",
  "floralwhite",
  "forestgreen",
  "fuchsia",
  "gainsboro",
  "ghostwhite",
  "gold",
  "goldenrod",
  "gray",
  "green",
  "greenyellow",
  "grey",
  "honeydew",
  "hotpink",
  "indianred",
  "indigo",
  "ivory",
  "khaki",
  "lavender",
  "lavenderblush",
  "lawngreen",
  "lemonchiffon",
  "lightblue",
  "lightcoral",
  "lightcyan",
  "lightgoldenrodyellow",
  "lightgray",
  "lightgreen",
  "lightgrey",
  "lightpink",
  "lightsalmon",
  "lightseagreen",
  "lightskyblue",
  "lightslategray",
  "lightslategrey",
  "lightsteelblue",
  "lightyellow",
  "lime",
  "limegreen",
  "linen",
  "magenta",
  "maroon",
  "mediumaquamarine",
  "mediumblue",
  "mediumorchid",
  "mediumpurple",
  "mediumseagreen",
  "mediumslateblue",
  "mediumspringgreen",
  "mediumturquoise",
  "mediumvioletred",
  "midnightblue",
  "mintcream",
  "mistyrose",
  "moccasin",
  "navajowhite",
  "navy",
  "oldlace",
  "olive",
  "olivedrab",
  "orange",
  "orangered",
  "orchid",
  "palegoldenrod",
  "palegreen",
  "paleturquoise",
  "palevioletred",
  "papayawhip",
  "peachpuff",
  "peru",
  "pink",
  "plum",
  "powderblue",
  "purple",
  "rebeccapurple",
  "red",
  "rosybrown",
  "royalblue",
  "saddlebrown",
  "salmon",
  "sandybrown",
  "seagreen",
  "seashell",
  "sienna",
  "silver",
  "skyblue",
  "slateblue",
  "slategray",
  "slategrey",
  "snow",
  "springgreen",
  "steelblue",
  "tan",
  "teal",
  "thistle",
  "tomato",
  "turquoise",
  "violet",
  "wheat",
  "white",
  "whitesmoke",
  "yellow",
  "yellowgreen",
];

const ALLOWED = new Set([
  "transparent",
  "currentcolor",
  "none",
  "inherit",
  "canvas",
  "canvastext",
  "linktext",
  "visitedtext",
  "activetext",
  "buttonface",
  "buttontext",
  "buttonborder",
  "field",
  "fieldtext",
  "highlight",
  "highlighttext",
  "selecteditem",
  "selecteditemtext",
  "mark",
  "marktext",
  "graytext",
  "accentcolor",
  "accentcolortext",
]);

const FUNCTION_RE = new RegExp(
  `\\b(?:${COLOR_FUNCTIONS.join("|")})\\s*\\(`,
  "g",
);
// A color word inside a longer name, such as --color-red-flag, is not a color.
const NAMED_RE = new RegExp(
  `(?<![\\w-])(?:${NAMED_COLORS.join("|")})(?![\\w-])`,
  "gi",
);
const HEX_RE = /#([0-9a-fA-F]+)\b/g;
const PROPERTY_RE = /(--[\w-]+)\s*:/g;
const VAR_RE = /var\(\s*(--[\w-]+)\s*/g;
const IMPORT_RE = /@import\s+(?:url\(\s*)?["']([^"']+)["']/g;
const STATIC_CSS_IMPORT_RE =
  /^[ \t]*import\s+(?:[^;\n]*?\sfrom\s+)?["']([^"']+\.css)["']/gm;
const DYNAMIC_CSS_IMPORT_RE = /\bimport\(\s*["']([^"']+\.css)["']\s*\)/g;
const ATTRIBUTE_RE =
  /(?<![\w:-])(style:[\w-]+|style|fill|stroke|color|stop-color|flood-color)\s*=\s*(["'{])/gi;
const LITERAL_RE = /'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`/g;
// Scripts use names such as red for other things, so only unmistakable colors count.
const SCRIPT_COLOR_RE = new RegExp(
  `(?<=["'\`\\s:,(])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\\b|\\b(?:${COLOR_FUNCTIONS.join("|")})\\(\\s*(?:[\\d.]|in\\s|srgb|display-p3)[^)]*\\)?`,
  "g",
);

// Blanking keeps every offset and newline, so reported lines stay true.
const blank = (segment) => segment.replace(/[^\n]/g, " ");

function prepareCss(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\/|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'/g, blank)
    .replace(/url\([^)]*\)/gi, blank);
}

function lineAt(text, offset) {
  let line = 1;
  for (let i = 0; i < offset && i < text.length; i++)
    if (text[i] === "\n") line++;
  return line;
}

function lineCount(text) {
  if (text === "") return 0;
  const breaks = (text.match(/\n/g) ?? []).length;
  return breaks + (text.endsWith("\n") ? 0 : 1);
}

/** Visit every declaration value, including nested rules and style attributes. */
function walkDeclarations(text, visit) {
  let parens = 0;
  let start = 0;
  const declaration = (end) => {
    let depth = 0;
    for (let i = start; i < end; i++) {
      const character = text[i];
      if (character === "(") depth++;
      else if (character === ")") depth--;
      else if (character === ":" && depth === 0) {
        visit(i + 1, text.slice(i + 1, end));
        return;
      }
    }
  };
  for (let i = 0; i < text.length; i++) {
    const character = text[i];
    if (character === "(") parens++;
    else if (character === ")") parens--;
    else if (parens === 0) {
      if (character === "{") start = i + 1;
      else if (character === "}" || character === ";") {
        declaration(i);
        start = i + 1;
      }
    }
  }
  declaration(text.length);
}

function colorMatches(value) {
  // Grid line names in brackets are identifiers, not colors.
  const text = value.replace(/\[[^\]]*\]/g, blank);
  const found = [];
  for (const match of text.matchAll(HEX_RE))
    if ([3, 4, 6, 8].includes(match[1].length))
      found.push({ offset: match.index, text: match[0] });
  for (const match of text.matchAll(FUNCTION_RE))
    found.push({ offset: match.index, text: match[0].trim() });
  for (const match of text.matchAll(NAMED_RE))
    if (!ALLOWED.has(match[0].toLowerCase()))
      found.push({ offset: match.index, text: match[0] });
  return found;
}

function varUses(text) {
  const uses = [];
  for (const match of text.matchAll(VAR_RE)) {
    let depth = 1;
    let fallback = false;
    for (let i = match.index + match[0].length; i < text.length; i++) {
      const character = text[i];
      if (character === "(") depth++;
      else if (character === ")") {
        depth--;
        if (depth === 0) break;
      } else if (character === "," && depth === 1) fallback = true;
    }
    uses.push({ offset: match.index, name: match[1], fallback });
  }
  return uses;
}

function importsOf(text) {
  const noComments = text.replace(/\/\*[\s\S]*?\*\//g, blank);
  return [...noComments.matchAll(IMPORT_RE)].map((match) => ({
    spec: match[1],
    offset: match.index,
  }));
}

function svelteParts(text) {
  const noComments = text.replace(/<!--[\s\S]*?-->/g, blank);
  const blocks = [];
  const withoutStyle = noComments.replace(
    /<style\b[^>]*>([\s\S]*?)<\/style>/gi,
    (match, inner, offset) => {
      blocks.push({ offset: offset + match.indexOf(">") + 1, inner });
      return blank(match);
    },
  );
  const forAttributes = withoutStyle.replace(
    /<script\b[^>]*>[\s\S]*?<\/script>/gi,
    blank,
  );
  return { blocks, forAttributes };
}

/** Keep only the script blocks of a component, at their own offsets. */
function scriptsOf(text) {
  let kept = blank(text);
  for (const match of text.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) {
    const start = match.index + match[0].indexOf(">") + 1;
    kept =
      kept.slice(0, start) + match[1] + kept.slice(start + match[1].length);
  }
  return kept;
}

/** Return the end of a balanced {expression} that starts at the offset. */
function expressionEnd(text, start) {
  let depth = 0;
  for (let i = start; i < text.length; i++)
    if (text[i] === "{") depth++;
    else if (text[i] === "}" && --depth === 0) return i;
  return text.length;
}

/** Split an attribute value into plain text and the literals of its expressions. */
function valueParts(text, offset) {
  const parts = [];
  let plain = text;
  for (let i = text.indexOf("{"); i >= 0; i = text.indexOf("{", i)) {
    const end = expressionEnd(text, i);
    const expression = text.slice(i + 1, end);
    for (const match of expression.matchAll(LITERAL_RE))
      parts.push(
        ...valueParts(match[0].slice(1, -1), offset + i + 1 + match.index + 1),
      );
    plain =
      plain.slice(0, i) + blank(text.slice(i, end + 1)) + plain.slice(end + 1);
    i = end + 1;
  }
  return [{ text: plain, offset }, ...parts];
}

function allowedImport(path, spec) {
  return (
    (path === "main.ts" && spec === "./styles/index.css") ||
    (path === "rendering/map.ts" && spec === "maplibre-gl/dist/maplibre-gl.css")
  );
}

/** Check a map of path to text, with paths relative to apps/web/src. */
export function checkStyles(files) {
  const findings = [];
  const paths = Object.keys(files).sort();
  const add = (path, offset, reason) =>
    findings.push({ path, line: lineAt(files[path] ?? "", offset), reason });

  const cssPaths = paths.filter((path) => path.endsWith(".css"));
  const prepared = new Map(
    cssPaths.map((path) => [path, prepareCss(files[path])]),
  );

  const defined = new Set();
  for (const path of cssPaths)
    for (const match of prepared.get(path).matchAll(PROPERTY_RE))
      defined.add(match[1]);
  const roles = new Set();
  if (files[DARK] === undefined) add(DARK, 0, `${DARK} is missing.`);
  else
    for (const match of prepared.get(DARK).matchAll(PROPERTY_RE))
      roles.add(match[1]);

  const addColor = (path, offset, color) =>
    add(
      path,
      offset,
      `Hand-written color "${color}". Use a role from the theme files.`,
    );
  const scanValue = (path, text, base) => {
    for (const color of colorMatches(text))
      addColor(path, base + color.offset, color.text);
  };
  const scanColors = (path, text, base) =>
    walkDeclarations(text, (start, value) =>
      scanValue(path, value, base + start),
    );
  const scanScheme = (path, text, base) => {
    const offset = text.indexOf("prefers-color-scheme");
    if (offset >= 0)
      add(
        path,
        base + offset,
        "prefers-color-scheme in a stylesheet. data-theme is the only theme switch.",
      );
  };
  const scanVars = (path, text, base) => {
    for (const use of varUses(text)) {
      if (use.name.startsWith("--color-")) {
        if (!roles.has(use.name))
          add(
            path,
            base + use.offset,
            `Color role ${use.name} is not defined by the generated themes.`,
          );
      } else if (!defined.has(use.name) && !use.fallback)
        add(
          path,
          base + use.offset,
          `Custom property ${use.name} is not defined by any stylesheet, and has no fallback.`,
        );
    }
  };

  const edges = new Map();
  const imported = new Set();
  for (const path of cssPaths) {
    const text = prepared.get(path);
    if (!path.startsWith(THEME_DIR)) {
      for (const match of text.matchAll(PROPERTY_RE))
        if (roles.has(match[1]))
          add(
            path,
            match.index,
            `Color role ${match[1]} is set outside the theme files.`,
          );
      scanColors(path, text, 0);
      scanVars(path, text, 0);
    }
    scanScheme(path, text, 0);
    if (path !== TOKENS && !path.startsWith(THEME_DIR)) {
      const lines = lineCount(files[path]);
      if (lines > LINE_LIMIT)
        add(
          path,
          0,
          `Stylesheet has ${lines} lines, and the limit is ${LINE_LIMIT}.`,
        );
    }
    for (const { spec, offset } of importsOf(files[path])) {
      if (!spec.startsWith("./") && !spec.startsWith("../")) continue;
      const target = posix.normalize(posix.join(posix.dirname(path), spec));
      if (files[target] === undefined) {
        add(path, offset, `Import of a missing file: ${spec}.`);
        continue;
      }
      if (imported.has(target))
        add(path, offset, `Duplicate import of ${target}.`);
      imported.add(target);
      const list = edges.get(path) ?? [];
      list.push(target);
      edges.set(path, list);
    }
  }

  if (!files["main.ts"]?.includes('import "./styles/index.css"'))
    add("main.ts", 0, `main.ts does not import ${INDEX}.`);
  if (files[INDEX] === undefined) add(INDEX, 0, `${INDEX} is missing.`);
  else {
    const reached = new Set([INDEX]);
    const queue = [INDEX];
    while (queue.length) {
      const path = queue.shift();
      for (const target of edges.get(path) ?? [])
        if (!reached.has(target)) {
          reached.add(target);
          queue.push(target);
        }
    }
    for (const path of cssPaths)
      if (!reached.has(path))
        add(path, 0, "Stylesheet is not imported by styles/index.css.");
  }

  for (const path of paths) {
    const text = files[path];
    for (const match of text.matchAll(/--palette-[\w-]*/g))
      add(
        path,
        match.index,
        `Palette name ${match[0]} in application code. Use a role, not the palette.`,
      );

    if (path.endsWith(".svelte")) {
      const { blocks, forAttributes } = svelteParts(text);
      for (const block of blocks) {
        const inner = prepareCss(block.inner);
        scanColors(path, inner, block.offset);
        scanVars(path, inner, block.offset);
        scanScheme(path, inner, block.offset);
        for (const { spec, offset } of importsOf(block.inner))
          add(
            path,
            block.offset + offset,
            `Stylesheet import "${spec}" in a component.`,
          );
      }
      for (const match of forAttributes.matchAll(ATTRIBUTE_RE)) {
        const open = match.index + match[0].length - 1;
        const quote = match[2];
        let end = open;
        if (quote === "{") end = expressionEnd(forAttributes, open) + 1;
        else
          for (end = open + 1; end < forAttributes.length; end++) {
            if (forAttributes[end] === quote) break;
            if (forAttributes[end] === "{")
              end = expressionEnd(forAttributes, end);
          }
        const start = quote === "{" ? open : open + 1;
        for (const part of valueParts(forAttributes.slice(start, end), start)) {
          const cleaned = prepareCss(part.text);
          if (match[1].toLowerCase() === "style" && cleaned.includes(":"))
            scanColors(path, cleaned, part.offset);
          else scanValue(path, cleaned, part.offset);
          scanVars(path, cleaned, part.offset);
        }
      }
    }

    if (/(?<!\.test)\.ts$|\.svelte$/.test(path)) {
      const script = path.endsWith(".ts") ? text : scriptsOf(text);
      const code = script
        .replace(/\/\*[\s\S]*?\*\//g, blank)
        .replace(/(?<=^|\s)\/\/[^\n]*/g, blank);
      for (const match of code.matchAll(SCRIPT_COLOR_RE))
        addColor(path, match.index, match[0]);
    }

    if (path.endsWith(".svelte") || path.endsWith(".ts")) {
      for (const regex of [STATIC_CSS_IMPORT_RE, DYNAMIC_CSS_IMPORT_RE])
        for (const match of text.matchAll(regex)) {
          const spec = match[1];
          if (!allowedImport(path, spec))
            add(
              path,
              match.index,
              `Stylesheet import "${spec}" outside styles/index.css.`,
            );
        }
    }
  }

  return findings.sort(
    (a, b) =>
      a.path.localeCompare(b.path) ||
      a.line - b.line ||
      a.reason.localeCompare(b.reason),
  );
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const root = resolve(import.meta.dirname, "..");
  const files = {};
  const walk = (directory, prefix) => {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(join(directory, entry.name), path);
      else files[path] = readFileSync(join(directory, entry.name), "utf8");
    }
  };
  walk(resolve(root, "apps/web/src"), "");
  const findings = checkStyles(files);
  if (findings.length) {
    for (const { path, line, reason } of findings)
      console.error(`apps/web/src/${path}:${line}: ${reason}`);
    console.error(`${findings.length} style findings.`);
    process.exitCode = 1;
  } else console.log("Style check passed.");
}
