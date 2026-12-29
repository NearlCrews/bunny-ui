import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = join(import.meta.dirname, "..");

/** Wording that a person would not say aloud, and what to write in its place. */
const ODD: readonly (readonly [RegExp, string])[] = [
  [/\bnot known\b(?! (yet|here)\b)/i, 'write "unknown"'],
  [/\bnobody knows\b/i, "say what can have happened"],
  [/\bnot known yet if\b/i, "say what BunnyUI waits for"],
  [/\brequires? [\w: ]*permission\b/i, "name what an account can do"],
  [/\b(needs?|requires?) [a-z]+:[a-z]+\b/, "name what an account can do"],
  [/\bat present\b|\bpresent (settings|form|time)\b/i, 'write "current"'],
  [/\bnone of [\w ]{1,30}? (is|has|was)\b/i, 'write "are" or "have"'],
  [/\bheard only over\b/i, "say how the radio reaches the person"],
  [/\bfor those\b|\bthat only MQTT\b/i, "name the radios"],
  [/\b(over|through) the internet\b|\bthrough MQTT\b/i, 'write "over MQTT"'],
  [/\beveryone nearby\b/i, "name the channel"],
  [/\bchannel keys?\b/i, 'write "channel password"'],
  [
    /\btrac(e|ed|ing) (a|the|its) route\b|\btraced route\b/i,
    'write "traceroute"',
  ],
  [/\bother IDs\b/i, 'write "previous IDs"'],
  [/, port (\{|\d)/, "write the address as host:port"],
  [/\bUnresolved (sender|node|destination)\b/, 'write "Unknown"'],
];

function withoutComments(text: string): string {
  return text
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|\s)\/\/.*$/gm, "$1")
    .replace(/\s+/g, " ");
}

describe("the words of the interface", () => {
  const files = readdirSync(ROOT, { recursive: true, encoding: "utf8" }).filter(
    (name) =>
      /\.(svelte|ts)$/.test(name) &&
      !/\.test\.ts$|(^|\/)contracts\/|Catalog\.svelte$|fixtures\.ts$/.test(
        name,
      ),
  );

  it("reads as a person would say it", () => {
    expect(files.length).toBeGreaterThan(200);
    const found = files.flatMap((name) => {
      const text = withoutComments(readFileSync(join(ROOT, name), "utf8"));
      return ODD.flatMap(([pattern, advice]) => {
        const match = pattern.exec(text);
        return match ? [`${name}: "${match[0]}", ${advice}`] : [];
      });
    });
    expect(found).toEqual([]);
  });
});
