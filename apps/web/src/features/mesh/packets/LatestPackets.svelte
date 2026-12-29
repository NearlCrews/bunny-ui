<script lang="ts">
  import Button from "../../../ui/Button.svelte";
  import Notice from "../../../ui/Notice.svelte";
  import type { MeshState } from "../mesh-state.svelte";
  import { clockTime, shortAgo } from "../radio-words";
  import { movementDetail, movementTitle } from "./movements";
  import type { PacketView } from "./packet-view.svelte";
  import { radiosOf } from "./radios";

  let {
    view,
    mesh,
    title,
    frozen,
    onnavigate,
    onrefresh,
  }: {
    view: PacketView;
    mesh: MeshState;
    title: string;
    /** Nothing new arrives, so the rows show times of day. */
    frozen: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onrefresh: () => void;
  } = $props();

  const SHOWN = 20;
  const radios = $derived(radiosOf(mesh, view));
  const rows = $derived(view.movements?.slice(0, SHOWN) ?? null);
  const still = $derived(frozen || mesh.paused || view.failure !== "");
</script>

<h1 id="page-heading" tabindex="-1">{title}</h1>
{#if view.failure}
  <Notice title="The packets could not load" tone="error">
    {view.failure}
    <Button onclick={onrefresh}>Try again</Button>
  </Notice>
{/if}
{#if rows?.length}
  <p class="metadata">
    {mesh.paused ? "Paused. New packets are not added." : "Newest first."}
  </p>
  <ul class="radio-rows" aria-label={title}>
    {#each rows as movement (movement.id)}
      <li class="packet-row">
        <strong><bdi>{movementTitle(movement, radios)}</bdi></strong>
        <span class="metadata">{movementDetail(movement, radios)}</span>
        <time class="radio-row-value" datetime={movement.at}>
          {still
            ? clockTime(movement.at, view.time)
            : shortAgo(movement.at, view.time)}
        </time>
      </li>
    {/each}
  </ul>
{:else if rows}
  <p>No messages, routes, or new radios in the last 15 minutes.</p>
{:else if !view.failure}
  <p role="status">
    {mesh.paused
      ? "Paused. Resume live updates to see the packets."
      : "Loading…"}
  </p>
{/if}
<a
  class="text-link radio-all"
  href="/traffic"
  onclick={(event) => onnavigate(event, "/traffic")}
>
  Show all traffic
</a>
