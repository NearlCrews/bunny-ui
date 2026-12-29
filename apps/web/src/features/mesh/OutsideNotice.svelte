<script lang="ts">
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import type { MeshState } from "./mesh-state.svelte";

  let { mesh }: { mesh: MeshState } = $props();
</script>

<Notice title="Your filters leave this out">
  It does not match the filters or the time that you chose. You see the last
  known details.
  <Button onclick={mesh.clearFilters} disabled={mesh.paused}>
    Clear filters
  </Button>
</Notice>
