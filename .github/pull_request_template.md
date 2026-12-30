## Problem and resulting behavior

Describe the problem, its trigger, and what changes for the user or caller.

## Design and compatibility

Name the affected modules and public contracts. Include relevant API, plugin, configuration, or migration implications. Explain any new dependency or architectural change.

## Validation

List the relevant checks and results. Explain checks that did not run. Include meaningful failure cases, contract coverage, and desktop/compact UI evidence when applicable.

## Related documentation

Link the requirement or issue and any updated contracts, design references, or operational instructions. Omit sections that do not apply.

- [ ] Ordinary verification passed, with any skipped integration suites identified.
- [ ] Complete acceptance used `npm run verify:foundation`, including owned PostgreSQL and MQTT fixtures, compiled image and browser checks, restore, and the npm, Python, and Go dependency audits.
