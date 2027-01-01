<script lang="ts">
  import { onMount, type Snippet } from "svelte";
  import { isMqttHop } from "../../rendering/scene";
  import { resolveNodeDisplay } from "./labels";
  import type { MeshState } from "./mesh-state.svelte";
  import OutsideNotice from "./OutsideNotice.svelte";
  import { clockTime, lineSentence, longAgo, pairLinks } from "./radio-words";
  import RadioRow from "./RadioRow.svelte";
  import type { Workspace, WorkspaceLink } from "./types";

  let {
    mesh,
    data,
    link,
    frozen,
    children,
  }: {
    mesh: MeshState;
    data: Workspace;
    link: WorkspaceLink;
    frozen: boolean;
    children: Snippet;
  } = $props();

  let heading: HTMLHeadingElement;
  onMount(() => mesh.focusRadioHeading(link.id, heading));

  const nodes = $derived(new Map(data.nodes.map((item) => [item.id, item])));
  const nameOf = (id: string): string => resolveNodeDisplay(id, nodes).name;
  const pair = $derived(
    pairLinks(
      data.links.filter((item) => isMqttHop(item) === isMqttHop(link)),
      link,
    ),
  );
  const ends = $derived(
    [link.transmitter, link.receiver].flatMap((id) => nodes.get(id) ?? []),
  );
</script>

<h1 id="mesh-inspector-heading" tabindex="-1" bind:this={heading}>
  <bdi>{nameOf(link.transmitter)}</bdi> and
  <bdi>{nameOf(link.receiver)}</bdi>
</h1>
{#if mesh.outside}<OutsideNotice {mesh} />{/if}
<p>{lineSentence(pair.link, pair.reverse, nameOf)}</p>
<p class="metadata">
  {frozen
    ? `Last noticed at ${clockTime(pair.latest, data.reference_time)}.`
    : `Last noticed ${longAgo(pair.latest, data.reference_time).toLowerCase()}.`}
</p>
<ul class="radio-rows" aria-label="The two radios">
  {#each ends as node (node.id)}<RadioRow
      {node}
      look={mesh.looks.get(node.id)}
      now={data.reference_time}
      {frozen}
      onselect={(id) => mesh.select("node", id)}
    />{/each}
</ul>
{@render children()}
