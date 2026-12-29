<script lang="ts">
  import { storageCatalogFixtures } from "./fixtures";
  import { usageSentence, usedBytes } from "./format";
  import StorageDetails from "./StorageDetails.svelte";

  const uid = $props.id();
  const stories = storageCatalogFixtures();
  let selectedId = $state(stories[0]?.id ?? "");
  const selected = $derived(stories.find((story) => story.id === selectedId));
</script>

<section class="page-column" aria-labelledby={`${uid}-heading`}>
  <h3 id={`${uid}-heading`}>Storage in each state</h3>
  <p class="lede">
    Invented values. No database, disk, or server is asked for them.
  </p>
  <div class="ui-field">
    <label for={`${uid}-state`}>Storage state</label>
    <select id={`${uid}-state`} bind:value={selectedId}>
      {#each stories as story (story.id)}
        <option value={story.id}>{story.label}</option>
      {/each}
    </select>
  </div>
  {#if selected}
    <p class="metadata">{selected.description}</p>
    <p>
      {usageSentence(
        usedBytes(selected.status),
        selected.status.policy.limit_bytes,
        true,
      )}
    </p>
    <StorageDetails status={selected.status} />
  {/if}
</section>
