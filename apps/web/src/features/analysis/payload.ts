const PARTS = /"(?:[^"\\]|\\.)*"|[{}[\],]/g;

/** Add line breaks to JSON, and change nothing else. A string is one part. */
export function withLineBreaks(json: string): string {
  let depth = 0;
  const line = (change = 0): string => {
    depth = Math.max(0, depth + change);
    return `\n${"  ".repeat(depth)}`;
  };
  return json.replace(PARTS, (part) => {
    if (part === "{" || part === "[") return part + line(1);
    if (part === "}" || part === "]") return line(-1) + part;
    return part === "," ? part + line() : part;
  });
}
