import { spawnSync } from "node:child_process";

// gofmt always reports success, so its output decides.
const gofmt =
  'changes=$(gofmt -d publisher) && printf "%s" "$changes" && test -z "$changes"';

const gates = {
  format: [
    ["npx", "biome", "format", "."],
    ["npx", "prettier", "--check", "experiments/rendering/**/*.svelte"],
    ["npx", "prettier", "--check", "apps/web/**/*.svelte"],
    ["uv", "run", "--locked", "ruff", "format", "--check", "."],
    ["sh", "-c", gofmt],
  ],
  lint: [
    ["npx", "biome", "lint", "."],
    ["npx", "eslint", "experiments/rendering"],
    ["npx", "eslint", "apps/web"],
    ["npm", "run", "boundaries"],
    ["npm", "run", "themes:check"],
    ["npm", "run", "styles:check"],
    ["uv", "run", "--locked", "ruff", "check", "."],
    ["go", "-C", "publisher", "vet", "./..."],
  ],
  types: [
    ["npx", "tsc", "--noEmit"],
    ["npx", "svelte-check", "--tsconfig", "./tsconfig.json"],
    ["uv", "run", "--locked", "pyright"],
  ],
  test: [
    ["node", "--test", "scripts/web_budget_graph.test.mjs"],
    ["node", "--test", "scripts/client-contracts.test.mjs"],
    ["node", "--test", "scripts/check-gates.test.mjs"],
    ["node", "--test", "scripts/themes.test.mjs"],
    ["node", "--test", "scripts/check_styles.test.mjs"],
    [
      "npx",
      "vitest",
      "run",
      "--allowOnly=false",
      "--dir",
      "experiments/rendering/src",
    ],
    ["npx", "vitest", "run", "--allowOnly=false", "--dir", "apps/web"],
    ["uv", "run", "--locked", "pytest", "-m", "not integration"],
    ["npm", "run", "test:deploy"],
    ["go", "-C", "publisher", "test", "./..."],
  ],
  verify: [
    ["npm", "run", "format:check"],
    ["npm", "run", "lint"],
    ["npm", "run", "typecheck"],
    ["npm", "run", "test"],
    ["npm", "run", "test:integration"],
    ["npm", "run", "contracts:check"],
    ["npm", "run", "mqtt:schemas:check"],
    ["npm", "run", "build"],
    ["npm", "run", "build:web"],
    ["npm", "run", "budgets:web"],
  ],
};

const databaseConfig = "BUNNY_UI_TEST_DATABASE_CONFIG";
const brokerConfig = "BUNNY_UI_TEST_MQTT_CONFIG";
const integrationSuites = [
  { label: "PostgreSQL integration", needs: [databaseConfig] },
  { label: "MQTT transport integration", needs: [brokerConfig] },
  {
    label: "MQTT source runtime integration",
    needs: [databaseConfig, brokerConfig],
  },
];
const fixturesRequired =
  process.env.BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES === "1";

function missing(variables) {
  return variables.filter((variable) => !process.env[variable]);
}

function reportCoverage(heading) {
  console.log(`\n${heading}`);
  for (const { label, needs } of integrationSuites) {
    const absent = missing(needs);
    const status =
      absent.length === 0
        ? "included"
        : `SKIPPED, ${absent.join(" and ")} not set`;
    console.log(`  ${label}: ${status}`);
  }
  if (fixturesRequired) {
    console.log("  The remaining verify:foundation stages decide acceptance.");
  } else {
    console.log(
      "  Not run by verify: browser suites, image build, backup and restore, and dependency audits",
    );
    console.log("  Complete acceptance requires: npm run verify:foundation");
  }
}

function run(name) {
  for (const [command, ...args] of gates[name]) {
    const result = spawnSync(command, args, { stdio: "inherit" });
    if (result.error) throw result.error;
    if (result.status !== 0) {
      if (name === "verify") {
        console.error(
          `\nVerification failed at: ${[command, ...args].join(" ")}. Later checks did not run.`,
        );
      }
      return result.status ?? 1;
    }
  }
  return 0;
}

function verify() {
  const absent = missing([databaseConfig, brokerConfig]);
  if (fixturesRequired && absent.length > 0) {
    console.error(
      `Required integration fixtures are missing: ${absent.join(" and ")}.`,
    );
    return 1;
  }
  reportCoverage("Verification coverage:");
  const status = run("verify");
  if (status === 0) {
    reportCoverage("Verification checks passed with this coverage:");
  }
  return status;
}

const name = process.argv[2];
if (!Object.hasOwn(gates, name)) throw new Error(`Unknown check: ${name}`);
process.exitCode = name === "verify" ? verify() : run(name);
