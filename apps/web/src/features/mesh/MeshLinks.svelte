<script lang="ts">
  import type { Snippet } from "svelte";
  import { isMqttHop } from "../../rendering/scene";
  import {
    dateTime,
    pluralize,
    signal,
    evidenceLabel,
  } from "../../shared/format";
  import { chosenRadio, radioChoices } from "../../shared/radio-choice";
  import Button from "../../ui/Button.svelte";
  import RadioField from "../../ui/RadioField.svelte";
  import TableRegion from "../../ui/TableRegion.svelte";
  import Coverage from "./Coverage.svelte";
  import EmptyState from "./EmptyState.svelte";
  import {
    freshnessLabel,
    linkFreshnessLimit,
    linkSampleLabel,
    resolveNodeDisplay,
  } from "./labels";
  import MapOptions from "./MapOptions.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import { linkPairs } from "./link-pairs";
  import { clockTime, OVER_MQTT, shortAgo } from "./radio-words";
  import StableRows from "./StableRows.svelte";
  import type { Workspace } from "./types";

  let {
    mesh,
    data,
    frozen,
    graph,
    children,
  }: {
    mesh: MeshState;
    data: Workspace;
    frozen: boolean;
    /** The way to the drawing of the same links. */
    graph: Snippet;
    children: Snippet;
  } = $props();
  const id = $props.id();

  let open = $state(false);
  /** The radio that the rows are about. Empty means every one. */
  let of = $state("");
  const now = $derived(data.reference_time);
  const nodes = $derived(new Map(data.nodes.map((node) => [node.id, node])));
  const sources = $derived(
    new Map(data.sources.map((source) => [source.id, source.name])),
  );
  const nameOf = (node: string): string => resolveNodeDisplay(node, nodes).name;
  const cut = $derived(data.bounds.links_truncated);
  const radios = $derived(
    [
      ...new Set(
        cut
          ? nodes.keys()
          : data.links.flatMap((link) => [link.transmitter, link.receiver]),
      ),
    ].map((id) => ({
      id,
      name: nameOf(id),
      native_id: nodes.get(id)?.native_id ?? null,
      network_id: nodes.get(id)?.network_id ?? "",
    })),
  );
  /** A radio without a link any more leaves the choice, and every link returns. */
  const chosen = $derived(chosenRadio(radioChoices(radios), of)?.id ?? "");
  const links = $derived(
    chosen
      ? data.links.filter(
          (link) => link.transmitter === chosen || link.receiver === chosen,
        )
      : data.links,
  );
  $effect(() => {
    mesh.linksOf = chosen;
    return () => {
      mesh.linksOf = "";
    };
  });
  const contextKey = $derived(`${mesh.dataContextKey}|${chosen}`);
</script>

{#if data.links.length}
  <p class="metadata">
    How well radios hear each other. A higher signal is better.
  </p>
  <RadioField
    id={`${id}-of`}
    label="Show links of"
    hint={of ? "" : "Empty shows every radio."}
    nodes={radios}
    bind:value={of}
  />
  <StableRows items={linkPairs(links)} {contextKey} noun="link" step={10}>
    {#snippet children(rows)}
      <table class="mesh-links">
        <caption class="sr-only">Links between two radios</caption>
        <thead>
          <tr>
            <th scope="col">Between</th>
            <th scope="col" class="numeric">Signal</th>
            <th scope="col" class="numeric">Heard</th>
          </tr>
        </thead>
        <tbody>
          {#each rows as { id: pair, radios: [one, other], link, latest, snr, mqtt } (pair)}
            <tr data-link-id={link.id}>
              <td>
                <Button
                  variant="quiet"
                  onclick={() => mesh.select("link", link.id)}
                >
                  <bdi>{nameOf(one)}</bdi> and <bdi>{nameOf(other)}</bdi>
                </Button>
              </td>
              <td class="numeric">
                {mqtt ? OVER_MQTT : snr === null ? "Unknown" : signal(snr)}
              </td>
              <td class="numeric">
                {(frozen ? clockTime : shortAgo)(latest, now)}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    {/snippet}
  </StableRows>
  {#if cut && !chosen}<p class="metadata">
      These links come from {data.links.length.toLocaleString("en-US")} of
      {data.bounds.total_links.toLocaleString("en-US")} reports, so some may be missing.
      Choose a radio above to see all of its links.
    </p>{:else if cut && mesh.missed === chosen}<p
      class="field-error"
      role="alert"
    >
      BunnyUI could not load every link of this radio, so some may be missing.
      It will try again with the next update.
    </p>{/if}
  {@render graph()}
{:else}
  <EmptyState
    empty={mesh.emptyStates?.links ?? null}
    paused={mesh.paused}
    onclear={mesh.clearFilters}
  />
{/if}
<MapOptions {mesh} label="Filters, every report, and exact values" bind:open>
  {@render children()}
  {#if open}
    <section aria-labelledby={`${id}-reports`}>
      <h2 id={`${id}-reports`}>
        {pluralize(links.length, "report")} from {pluralize(
          links.reduce((samples, link) => samples + link.sample_count, 0),
          "sample",
        )}
      </h2>
      <p class="metadata">
        Each row is one direction, as one radio reported it. A direction without
        a row was not reported.
      </p>
      <StableRows items={links} {contextKey} noun="report" step={25}>
        {#snippet children(rows)}
          <TableRegion label="Every report about a link">
            <table class="mesh-links">
              <thead>
                <tr>
                  <th scope="col">Sender, then listener</th>
                  <th scope="col" class="numeric">Mean signal (SNR)</th>
                  <th scope="col">Latest sample</th>
                </tr>
              </thead>
              <tbody>
                {#each rows as link (link.id)}
                  <tr data-link-id={link.id}>
                    <td>
                      <Button
                        variant="quiet"
                        onclick={() => mesh.select("link", link.id)}
                      >
                        <bdi>{nameOf(link.transmitter)}</bdi>
                        <span aria-hidden="true">→</span>
                        <span class="sr-only">to</span>
                        <bdi>{nameOf(link.receiver)}</bdi>
                      </Button>
                      <span class="metadata">
                        {evidenceLabel(link.evidence)}, reported by
                        <bdi>{nameOf(link.reporter)}</bdi> through
                        <bdi>
                          {sources.get(link.source_id) ?? link.source_id}
                        </bdi>
                      </span>
                    </td>
                    <td class="numeric">
                      {#if isMqttHop(link)}{OVER_MQTT}{:else}{signal(
                          link.snr_db,
                        )}
                        <span class="metadata">
                          {linkSampleLabel(link)}
                        </span>{/if}
                    </td>
                    <td>
                      {dateTime(link.observed_at)}
                      <span class="metadata">
                        {freshnessLabel(link.freshness)}. {linkFreshnessLimit(
                          link,
                        )}
                      </span>
                    </td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </TableRegion>
        {/snippet}
      </StableRows>
    </section>
    <Coverage {data} />
  {/if}
</MapOptions>
