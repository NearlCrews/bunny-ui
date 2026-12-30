import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const checker = fileURLToPath(new URL("./check.mjs", import.meta.url));
const root = dirname(dirname(checker));
const database = { BUNNY_UI_TEST_DATABASE_CONFIG: "/fictional/database.json" };
const broker = { BUNNY_UI_TEST_MQTT_CONFIG: "/fictional/broker.json" };
const required = { BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES: "1" };

// The real gate runs against a stand-in npm, so no project check executes here.
function verify(t, environment) {
  const directory = mkdtempSync(join(tmpdir(), "bunny-ui-gates-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  writeFileSync(
    join(directory, "npm"),
    '#!/bin/sh\necho "stage:$2"\n[ "$2" != "$FAIL_STAGE" ] || exit 7\n',
    { mode: 0o700 },
  );
  const result = spawnSync(process.execPath, [checker, "verify"], {
    encoding: "utf8",
    env: { PATH: directory, ...environment },
  });
  assert.equal(result.error, undefined);
  const lines = result.stdout.split("\n");
  const stages = lines.filter((line) => line.startsWith("stage:"));
  const first = lines.findIndex((line) => line.startsWith("stage:"));
  const last = lines.findLastIndex((line) => line.startsWith("stage:"));
  return {
    status: result.status,
    stages: stages.map((line) => line.slice("stage:".length)),
    before: skippedSuites(lines.slice(0, first)),
    after: skippedSuites(lines.slice(last + 1)),
    ending: lines.slice(last + 1).join("\n"),
  };
}

function skippedSuites(lines) {
  return lines
    .filter((line) => line.includes("SKIPPED"))
    .map((line) => line.trim().split(":")[0]);
}

test("ordinary verification succeeds and discloses each suite its fixtures cannot run", (t) => {
  const suites = [
    "PostgreSQL integration",
    "MQTT transport integration",
    "MQTT source runtime integration",
  ];
  for (const [environment, skipped] of [
    [{}, suites],
    [broker, [suites[0], suites[2]]],
    [database, [suites[1], suites[2]]],
    [{ ...database, ...broker }, []],
  ]) {
    const result = verify(t, environment);
    assert.equal(result.status, 0);
    assert.deepEqual(result.before, skipped);
    assert.deepEqual(result.after, skipped);
    assert.match(result.ending, /requires: npm run verify:foundation/);
  }
});

test("a failed stage keeps its status, stops later stages, and reports no success", (t) => {
  const complete = verify(t, {});
  const failed = verify(t, { FAIL_STAGE: "test:integration" });
  assert.equal(failed.status, 7);
  const position = complete.stages.indexOf("test:integration");
  assert.ok(position > 0 && position < complete.stages.length - 1);
  assert.deepEqual(failed.stages, complete.stages.slice(0, position + 1));
  assert.equal(failed.ending.trim(), "");
});

test("required fixtures fail before any stage when either configuration is absent", (t) => {
  for (const partial of [{}, database, broker]) {
    const result = verify(t, { ...required, ...partial });
    assert.equal(result.status, 1);
    assert.deepEqual(result.stages, []);
  }
  const provided = verify(t, { ...required, ...database, ...broker });
  assert.equal(provided.status, 0);
  assert.deepEqual(provided.stages, verify(t, {}).stages);
});

// A focused test hides the others, so each runner must refuse it. The scratch
// directory is inside the project, because the runners resolve their packages there.
function scratch(t) {
  mkdirSync(join(root, ".cache"), { recursive: true });
  const directory = mkdtempSync(join(root, ".cache", "focused-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  return directory;
}

function tool(name, args, environment = {}) {
  const result = spawnSync(join(root, "node_modules/.bin", name), args, {
    cwd: root,
    encoding: "utf8",
    env: {
      PATH: process.env.PATH,
      TMPDIR: tmpdir(),
      NO_COLOR: "1",
      ...environment,
    },
  });
  assert.equal(result.error, undefined);
  return { status: result.status, output: result.stdout + result.stderr };
}

function gateCommands(t, gate) {
  const directory = mkdtempSync(join(tmpdir(), "bunny-ui-gates-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  for (const name of ["node", "npx", "npm", "uv", "go"])
    writeFileSync(join(directory, name), '#!/bin/sh\necho "$@"\n', {
      mode: 0o700,
    });
  const result = spawnSync(process.execPath, [checker, gate], {
    encoding: "utf8",
    env: { PATH: directory },
  });
  assert.equal(result.status, 0);
  return result.stdout.split("\n").map((line) => line.split(" "));
}

const focused = (call) =>
  `${call}("runs", () => { ${call === "test.describe.serial.only" ? 'test("inside", () => {});' : ""} });\ntest("is hidden", () => { throw new Error(); });\n`;

test("every browser suite refuses a focused test", (t) => {
  const directory = scratch(t);
  writeFileSync(
    join(directory, "browser.json"),
    JSON.stringify({
      fixture_only: true,
      live_mqtt_fixture: true,
      origin: "http://127.0.0.1:9",
    }),
  );
  const specs = join(directory, "specs");
  mkdirSync(specs);
  const list = (config) => {
    const wrapper = join(directory, config);
    writeFileSync(
      wrapper,
      `import config from ${JSON.stringify(join(root, config))};
export default { ...config, testDir: ${JSON.stringify(specs)}, projects: undefined, webServer: undefined };
`,
    );
    return tool("playwright", ["test", "--list", "--config", wrapper], {
      BUNNY_UI_BROWSER_STATE: directory,
    });
  };
  const spec = join(specs, "focused.spec.ts");
  for (const config of [
    "playwright.config.ts",
    "playwright.foundation.config.ts",
    "playwright.mqtt.config.ts",
  ]) {
    for (const call of ["test", "test.only", "test.describe.serial.only"]) {
      writeFileSync(
        spec,
        `import { test } from "@playwright/test";\n${focused(call)}`,
      );
      const result = list(config);
      if (call === "test") assert.equal(result.status, 0, result.output);
      else {
        assert.notEqual(result.status, 0, `${config} accepted ${call}`);
        assert.match(result.output, /forbidOnly/);
      }
    }
  }
});

test("every unit test gate refuses a focused test", (t) => {
  const commands = gateCommands(t, "test").filter(
    ([name]) => name === "vitest",
  );
  assert.ok(commands.length > 0);
  for (const [, ...args] of commands) {
    const directory = scratch(t);
    const position = args.indexOf("--dir");
    assert.ok(position >= 0);
    writeFileSync(
      join(directory, "focused.test.ts"),
      `import { test } from "vitest";\n${focused("test.only")}`,
    );
    const result = tool("vitest", args.with(position + 1, directory));
    assert.notEqual(result.status, 0, `accepted by: ${args.join(" ")}`);
    assert.match(result.output, /Unexpected \.only modifier/);
  }
});

test("the lint gate reports a focused test as an error", () => {
  const { linter } = JSON.parse(readFileSync(join(root, "biome.json"), "utf8"));
  assert.equal(linter.rules.suspicious?.noFocusedTests, "error");
});

test("the lint and test gates run the theme and style checks", (t) => {
  const lint = gateCommands(t, "lint").map((call) => call.join(" "));
  assert.ok(lint.includes("run themes:check"), lint.join("\n"));
  assert.ok(lint.includes("run styles:check"), lint.join("\n"));
  const unit = gateCommands(t, "test").map((call) => call.join(" "));
  assert.ok(unit.includes("--test scripts/themes.test.mjs"), unit.join("\n"));
  assert.ok(
    unit.includes("--test scripts/check_styles.test.mjs"),
    unit.join("\n"),
  );
});
