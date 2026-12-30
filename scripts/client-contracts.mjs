import { mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createClient } from "@hey-api/openapi-ts";

async function files(directory, prefix = "") {
  const entries = await readdir(directory, { withFileTypes: true });
  const paths = await Promise.all(
    entries.map(async (entry) => {
      const path = join(prefix, entry.name);
      return entry.isDirectory()
        ? files(join(directory, entry.name), path)
        : [path];
    }),
  );
  return paths.flat().sort();
}

function replaceGenerated(text, previous, next) {
  if (text.split(previous).length !== 2)
    throw new Error(
      "The generated event client changed. Update its cursor and retry contract.",
    );
  return text.replace(previous, next);
}

async function eventContract(directory) {
  // OpenAPI describes the two inputs separately. The SDK can require one of them.
  const sdkPath = join(directory, "sdk.gen.ts");
  const sdk = await readFile(sdkPath, "utf8");
  const options =
    "Options<EventsApiV1EventsGetData, ThrowOnError, EventsApiV1EventsGetResponse>";
  const cursor =
    "({ query: { after: string } } | { headers: { 'Last-Event-ID': string } })";
  await writeFile(
    sdkPath,
    replaceGenerated(
      replaceGenerated(
        sdk,
        `options?: ${options}`,
        `options: ${options} & ${cursor}`,
      ),
      "url: '/api/v1/events',\n    ...options",
      "url: '/api/v1/events',\n    ...options,\n    sseMaxRetryAttempts: options.sseMaxRetryAttempts ?? 5",
    ),
  );

  const streamPath = join(directory, "core/serverSentEvents.gen.ts");
  let stream = await readFile(streamPath, "utf8");
  for (const [previous, next] of [
    [
      "      try {\n        const requestInit",
      "      let permanent = false;\n      let retryAfterMs = 0;\n      try {\n        const requestInit",
    ],
    [
      `        if (!response.ok) throw new Error(\`SSE failed: \${response.status} \${response.statusText}\`);`,
      `        if (!response.ok) {
          await response.body?.cancel().catch(() => {});
          const status = response.status;
          permanent = status >= 400 && status < 500 && status !== 408 && status !== 429;
          const retryAfter = response.headers.get('Retry-After');
          if (status === 429 && retryAfter && /^\\d+$/.test(retryAfter)) {
            retryAfterMs = Math.min(Number(retryAfter) * 1000, 2147483647);
          }
          throw new Error(\`SSE failed: \${status} \${response.statusText}\`);
        }`,
    ],
    [
      "if (sseMaxRetryAttempts !== undefined && attempt >= sseMaxRetryAttempts)",
      "if (permanent || (sseMaxRetryAttempts !== undefined && attempt >= sseMaxRetryAttempts))",
    ],
    ["await sleep(backoff);", "await sleep(Math.max(backoff, retryAfterMs));"],
    ["let buffer = '';", "let buffer = '';\n        let endedWithCr = false;"],
    [
      String.raw`            buffer += value;
            buffer = buffer.replace(/\r\n?/g, '\n'); // normalize line endings`,
      String.raw`            if (!value) continue;
            const chunk = endedWithCr && value.startsWith('\n') ? value.slice(1) : value;
            endedWithCr = value.endsWith('\r');
            buffer += chunk.replace(/\r\n?/g, '\n');`,
    ],
    [
      "            reader.cancel();",
      "            void reader.cancel().catch(() => {});",
    ],
    [
      "          reader.releaseLock();",
      "          await reader.cancel().catch(() => {});\n          reader.releaseLock();",
    ],
  ]) {
    stream = replaceGenerated(stream, previous, next);
  }
  await writeFile(streamPath, stream);
}

const check = process.argv.includes("--check");
for (const [input, destination] of [
  ["contracts/fixture-openapi.json", "contracts/client"],
  ["contracts/foundation-openapi.json", "contracts/foundation-client"],
]) {
  const temporary = check
    ? await mkdtemp(join(tmpdir(), "bunny-ui-client-"))
    : null;
  try {
    await createClient({
      input: JSON.parse(await readFile(input, "utf8")),
      output: temporary ?? destination,
      plugins: destination.endsWith("foundation-client")
        ? ["@hey-api/typescript", "@hey-api/client-fetch", "@hey-api/sdk"]
        : ["@hey-api/typescript"],
    });
    if (destination.endsWith("foundation-client"))
      await eventContract(temporary ?? destination);
    if (temporary) {
      const expected = await files(destination);
      const actual = await files(temporary);
      if (JSON.stringify(expected) !== JSON.stringify(actual)) {
        throw new Error(
          `Generated client file set has drifted: ${destination}`,
        );
      }
      for (const file of actual) {
        const checkedIn = await readFile(join(destination, file), "utf8");
        const generated = await readFile(join(temporary, file), "utf8");
        if (checkedIn !== generated)
          throw new Error(`Generated client drift: ${file}`);
      }
    }
  } finally {
    if (temporary) await rm(temporary, { recursive: true, force: true });
  }
}
