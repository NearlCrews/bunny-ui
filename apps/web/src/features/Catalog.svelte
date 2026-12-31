<script lang="ts">
  import type { Snippet } from "svelte";
  import RendererSurface from "../rendering/RendererSurface.svelte";
  import type { Scene, RenderMode } from "../rendering/contracts";
  import { rendererFixture } from "../rendering/fixtures";
  import Advanced from "../ui/Advanced.svelte";
  import Button from "../ui/Button.svelte";
  import ConfirmDialog from "../ui/ConfirmDialog.svelte";
  import Field from "../ui/Field.svelte";
  import LinkRow from "../ui/LinkRow.svelte";
  import Notice from "../ui/Notice.svelte";
  import TableRegion from "../ui/TableRegion.svelte";
  let {
    sourceTransportExample,
    ruleExample,
    messageExample,
    analysisExample,
  }: {
    sourceTransportExample?: Snippet;
    ruleExample?: Snippet;
    messageExample?: Snippet;
    analysisExample?: Snippet;
  } = $props();
  let count = $state(0);
  let example = $state("");
  let confirm = $state(false);
  let exampleScene = $state<Scene | null>(null);
  let renderMode = $state<RenderMode>("map");
  let renderSearch = $state("");
  let replacementExample = $state("");
  let replacementCleared = $state(false);
  const exampleNodes = $derived(
    exampleScene?.nodes
      .filter((node) =>
        `${node.name} ${node.id}`
          .toLowerCase()
          .includes(renderSearch.toLowerCase()),
      )
      .slice(0, 20) ?? [],
  );
  function selectExample(id: string): void {
    if (exampleScene) exampleScene = { ...exampleScene, selected: id };
  }
</script>

<a class="skip-link" href="#catalog-main">Skip to content</a>
<header class="catalog-header">
  <a class="brand" href="/nodes">
    <img src="/assets/icon.svg" width="28" height="28" alt="" />BunnyUI
  </a><span class="status-label"> Isolated component catalog </span>
</header>
<main id="catalog-main" class="catalog">
  <div class="page-heading">
    <div>
      <span class="eyebrow">Executable design reference / Foundation</span>
      <h1 id="page-heading" tabindex="-1">The workspace, consistently built</h1>
      <p class="lede">
        Shared semantic tokens and primitives for every core or plugin feature.
        These examples are deterministic, local, and independent of an
        authenticated backend.
      </p>
    </div>
  </div>
  <Notice title="Reference fixtures">
    Examples below describe component states. They are not measurements, live
    commands, or connected services.
  </Notice>
  <div class="catalog-grid">
    <section class="panel">
      <span class="eyebrow">01 / Actions</span>
      <h2>Clear hierarchy, visible state</h2>
      <div class="actions">
        <Button
          variant="primary"
          onclick={() => {
            count += 1;
          }}
        >
          Run local example
        </Button><Button
          onclick={() => {
            count = 0;
          }}
        >
          Reset example
        </Button><Button
          variant="quiet"
          onclick={() => {
            confirm = true;
          }}
        >
          Open confirmation
        </Button>
      </div>
      <div class="actions">
        <Button pending>Working…</Button><Button disabled>
          Send unavailable
        </Button>
      </div>
      <p class="metadata">
        Sending is unavailable because no command radio is connected.
      </p>
      <p role="status" class="action-status">
        Local example completed {count}
        {count === 1 ? "time" : "times"}.
      </p>
    </section>
    <section class="panel">
      <span class="eyebrow">02 / Fields</span>
      <h2>Labels and reasons stay visible</h2>
      <Field
        id="catalog-name"
        label="Source display name"
        bind:value={example}
        hint="A local label, separate from a node's native identity."
      /><Field
        id="catalog-error"
        label="Endpoint example"
        value="unavailable.example"
        error="No verified command path is available for this fixture."
      />
    </section>
    <section class="panel">
      <span class="eyebrow">03 / Rows</span>
      <h2>One row opens one page</h2>
      <ul class="link-rows">
        <LinkRow
          title="Requests"
          detail="Ask it for its position or its battery level"
          href="/catalog"
          onnavigate={(event) => event.preventDefault()}
        />
      </ul>
      <Advanced label="Advanced: an example">
        <p>Settings that few people need stay closed at the end of a page.</p>
      </Advanced>
    </section>
    <section class="panel">
      <span class="eyebrow">04 / Notices</span>
      <h2>Explain what the evidence supports</h2>
      <Notice title="Partial coverage">
        The source disconnected. Last known observations remain available with
        their timestamps.
      </Notice><Notice title="Permission denied" tone="error">
        This operation requires radio:command. Observation access remains
        available.
      </Notice><Notice title="No matching observations">
        Clear the filter or choose another time range. Missing data is not a
        zero.
      </Notice>
    </section>
    <section class="panel catalog-wide">
      <span class="eyebrow">05 / Evidence</span>
      <h2>Direction, reporter, and missing values</h2>
      <TableRegion label="Catalog directional evidence">
        <table>
          <caption>
            Synthetic samples, frozen at December 23, 2026, 00:00 UTC.
          </caption><thead>
            <tr>
              <th scope="col">Transmitter → receiver</th><th scope="col">
                Evidence
              </th><th scope="col">Receiver SNR</th><th scope="col">
                Provenance
              </th>
            </tr>
          </thead><tbody>
            <tr>
              <td>Field A → Field B</td><td>Reported neighbor</td><td
                class="numeric"
              >
                +0.0 dB
              </td><td>Field B reported hearing Field A</td>
            </tr><tr>
              <td>Field B → Field A</td><td>Not observed</td><td>
                Not reported
              </td><td>No independent reverse evidence</td>
            </tr><tr>
              <td>Ridge A → Ridge B</td><td>Local reception</td><td
                class="numeric"
              >
                +7.5 dB
              </td><td>Synthetic companion B</td>
            </tr>
          </tbody>
        </table>
      </TableRegion>
    </section>
    <section class="panel">
      <span class="eyebrow">06 / Empty and unavailable</span>
      <h2>No fabricated capability</h2>
      <div class="empty-state">
        <h3>Waiting for observations</h3>
        <p>
          The source has not published evidence yet. It is visible without
          claiming a healthy RF link.
        </p>
      </div>
      <dl>
        <div>
          <dt>Command path</dt>
          <dd>Unavailable</dd>
        </div>
        <div>
          <dt>Reason</dt>
          <dd>No authorized physical radio supports this operation.</dd>
        </div>
      </dl>
    </section>
    <section class="panel">
      <span class="eyebrow">07 / Command evidence</span>
      <h2>Acceptance is not execution</h2>
      <ol class="command-stages">
        <li>Accepted <span class="metadata">Durable request recorded</span></li>
        <li>
          Queued <span class="metadata">
            Waiting for an eligible physical source
          </span>
        </li>
        <li>
          Radio response: Unknown <span class="metadata">
            No transmission or response is implied
          </span>
        </li>
      </ol>
      <p class="metadata">This static reference does not submit a command.</p>
    </section>
    <section class="panel catalog-wide" data-testid="rendering-catalog">
      <span class="eyebrow">08 / Map and topology</span>
      <h2>One scene, replaceable renderers</h2>
      <p>
        5,000 fictional nodes, 10,000 directed evidence rows, and 1,000 nodes at
        50 shared coordinates. No network basemap or application API is used.
      </p>
      {#if exampleScene}
        <div class="actions">
          <fieldset class="catalog-render-modes">
            <legend>Catalog rendering view</legend>
            {#each ["map", "topology"] as mode (mode)}
              <label>
                <input
                  type="radio"
                  name="catalog-render-mode"
                  checked={renderMode === mode}
                  onchange={() => {
                    renderMode = mode as RenderMode;
                  }}
                />{mode === "map" ? "Map" : "Topology"}
              </label>
            {/each}
          </fieldset>
          <label>
            <input
              type="checkbox"
              checked={exampleScene.showAllLinks ?? false}
              onchange={(event) => {
                if (exampleScene)
                  exampleScene = {
                    ...exampleScene,
                    showAllLinks: event.currentTarget.checked,
                  };
              }}
            />Show all catalog links
          </label>
          <Button
            onclick={() => {
              exampleScene = null;
            }}
          >
            Unload rendering example
          </Button>
        </div>
        <div class="catalog-render-stage">
          <RendererSurface
            scene={exampleScene}
            mode={renderMode}
            onselect={selectExample}
          />
        </div>
        <div class="catalog-render-alternative">
          <Field
            id="catalog-node-search"
            label="Find a catalog node"
            type="search"
            bind:value={renderSearch}
          />
          <p class="metadata">
            First 20 matching nodes. Search all 5,000 by name or ID. Selection: <output
              data-testid="catalog-selection"
            >
              {exampleScene.nodes.find(
                (node) => node.id === exampleScene?.selected,
              )?.name ?? "None"}
            </output>
          </p>
          <ul>
            {#each exampleNodes as node (node.id)}<li>
                <Button
                  aria-pressed={node.id === exampleScene.selected}
                  onclick={() => selectExample(node.id)}
                >
                  Select {node.name}
                </Button>
              </li>{/each}
          </ul>
        </div>
      {:else}<Button
          onclick={() => {
            exampleScene = rendererFixture();
          }}
        >
          Load 5,000-node rendering example
        </Button>{/if}
    </section>
    <section class="panel catalog-wide">
      <span class="eyebrow">09 / Source setup</span>
      <h2>Configured status never reveals a saved secret</h2>
      <p>
        Fictional broker credentials: <strong>Configured · Write only</strong>.
        Replacement fields start empty, and submitted values clear after each
        attempt. Saved connection checks identify the exact configuration
        revision they verified.
      </p>
      <Field
        id="catalog-secret-replacement"
        label="Replacement password example"
        type="password"
        autocomplete="new-password"
        bind:value={replacementExample}
        hint="Local example only. No broker, API, or saved credential is accessed."
      />
      <div class="actions">
        <Button
          disabled={!replacementExample}
          onclick={() => {
            replacementExample = "";
            replacementCleared = true;
          }}
        >
          Clear replacement example
        </Button>
      </div>
      <p class="action-status" role="status">
        {replacementCleared
          ? "The local replacement field was cleared. No credential was saved."
          : "The configured credential cannot be retrieved through this field."}
      </p>
      <Notice title="Connection check succeeded · Revision 7">
        Frozen reference state: connection and subscription succeeded for
        revision 7. Radio reachability and command support remain unverified.
      </Notice>
    </section>
    {#if sourceTransportExample}<section class="panel catalog-wide">
        <span class="eyebrow">10 / Direct radio health</span>
        <h2>Transport availability is separate from mesh signal</h2>
        {@render sourceTransportExample()}
      </section>{/if}
    {#if ruleExample}<section class="panel catalog-wide">
        <span class="eyebrow">11 / Rule outcome</span>
        <h2>A dry run never looks like something that happened</h2>
        {@render ruleExample()}
      </section>{/if}
    {#if messageExample}<section class="panel catalog-wide">
        <span class="eyebrow">12 / Messages</span>
        <h2>A message counts as delivered only after a confirmation</h2>
        {@render messageExample()}
      </section>{/if}
    {#if analysisExample}<section class="panel catalog-wide">
        <span class="eyebrow">13 / Analysis</span>
        <h2>An answer never looks more certain than its evidence</h2>
        {@render analysisExample()}
      </section>{/if}
  </div>
  <p class="catalog-footer">
    The catalog covers shared foundation primitives and the production map and
    topology adapters, write-only source setup, rule outcomes, messages, and
    analysis.
  </p>
</main>
<ConfirmDialog
  open={confirm}
  title="Reset the local example?"
  description="This changes only the catalog's local counter. No service or radio is contacted."
  action="Reset local counter"
  onconfirm={() => {
    count = 0;
    confirm = false;
  }}
  oncancel={() => {
    confirm = false;
  }}
/>
