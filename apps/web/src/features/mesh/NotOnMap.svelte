<script lang="ts">
  import Notice from "../../ui/Notice.svelte";
  import type { MeshState } from "./mesh-state.svelte";

  let { mesh }: { mesh: MeshState } = $props();
</script>

<!-- Every line and most packets end at the own radio, so nothing is drawn without it. -->
{#if mesh.unplaced}
  <div class="not-on-map">
    <Notice>
      <strong><bdi>{mesh.unplaced.name}</bdi> is not on the map</strong>
      <p>Open the radio's Place on the map page to add its position.</p>
    </Notice>
  </div>
{/if}
