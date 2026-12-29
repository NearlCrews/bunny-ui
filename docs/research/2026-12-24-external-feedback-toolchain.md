# Verification gate and CI toolchain inputs

Sources fetched December 24, 2026. This record covers the F-14 correction: visible skips, required integration coverage, dependency audits, and a CI workflow definition. The workflow has not run on a hosted runner. Local results belong in the external review adjudication record.

## Action pins

The workflow pins each action to a full commit SHA and keeps its release version in a comment.

| Action | Release | Commit |
| --- | --- | --- |
| `actions/checkout` | [v7.0.1](https://github.com/actions/checkout/releases/tag/v7.0.1) | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-node` | [v7.2.0](https://github.com/actions/setup-node/releases/tag/v7.2.0) | `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` |
| `astral-sh/setup-uv` | [v10.4.2](https://github.com/astral-sh/setup-uv/releases/tag/v10.4.2) | `36300bab3f61b84e19f32b6bd26b7897f3c7e951` |

Workflow structure follows the [GitHub workflow syntax reference](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax).

## Workflow policy

- Use the hosted Linux AMD64 `ubuntu-24.04` runner and its local Docker engine. The repository gate owns its fixtures, so the workflow declares no service containers.
- Keep Node 26.15.1, npm 12.2.3, Python 3.14.10, and uv 0.14.0. The workflow confirms the exact versions before the gate starts.
- Grant only `contents: read`, use no repository secrets, and do not persist checkout credentials. Pull requests use `pull_request`, never `pull_request_target`.
- Upload no artifacts or fixture diagnostics. Private fixture directories stay on the ephemeral runner.
- Cancel superseded runs for the same ref and stop after 45 minutes.
- Cache only uv downloads. The locked sync still checks package hashes.

## Coverage policy

Ordinary `npm run verify` works without fixtures. It names the skipped integration suites and their missing configuration before and after the checks.

`npm run verify:foundation` supplies owned PostgreSQL and MQTT fixtures and sets `BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES=1`. Any skipped backend test with the `integration` marker then fails, including a module skipped during collection. Tests without that marker retain intentional platform skips, such as the private D-Bus case when `dbus-daemon` is absent.

The complete gate ends with the runtime npm audit and the Python dependency audit. Both contact public advisory services with dependency names and versions, so a new advisory or a service outage can fail an unchanged source tree. Passing results are dated evidence, not a permanent security claim.

## Dependency update policy

Dependabot proposes weekly GitHub Actions, npm, and uv updates. Version updates wait seven days after publication; security updates do not use that delay. The [current Dependabot reference](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#cooldown) explicitly supports all three ecosystems. Every proposed update still needs the normal dependency review and the complete gate.

The [Node release index](https://nodejs.org/dist/index.json) lists npm 11.21.3 for Node 26.15.1. CI therefore bootstraps the repository's exact npm 12.2.3 package-manager pin before installing the locked application. Its one-step static-audit exception applies only to that pinned bootstrap, with lifecycle scripts disabled.

Local workflow validation uses [actionlint 1.7.12](https://github.com/rhysd/actionlint/releases/tag/v1.7.12) and [zizmor 1.33.1](https://pypi.org/project/zizmor/1.33.1/). Zizmor runs in offline mode, without repository credentials or online audits. These are isolated validation tools, not application dependencies.
