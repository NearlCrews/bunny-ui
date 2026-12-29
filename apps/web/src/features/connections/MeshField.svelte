<script lang="ts">
  import { MESH_GROUP_HINT } from "../../shared/record-labels";
  import type { MeshChoice } from "./mesh-choice.svelte";

  let { choice }: { choice: MeshChoice } = $props();
</script>

{#if choice.several}
  <div class="ui-field">
    <label for="its-mesh">Mesh group</label><select
      id="its-mesh"
      aria-describedby="its-mesh-hint"
      bind:value={choice.id}
    >
      {#each choice.networks as network (network.id)}<option value={network.id}>
          {network.name}
        </option>{/each}
    </select>
    <p class="field-hint" id="its-mesh-hint">{MESH_GROUP_HINT}</p>
  </div>
{/if}
