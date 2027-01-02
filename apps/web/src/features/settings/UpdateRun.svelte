<script lang="ts">
  import { onMount } from "svelte";
  import { startPolling } from "../../shared/poll";
  import { type UpdateState, updatesApi } from "../../shared/updates-api";
  import CommandText from "./CommandText.svelte";

  let {
    updates = $bindable(),
    replaced,
  }: {
    updates: UpdateState;
    /** The version that ran when the page first saw this update. */
    replaced: string;
  } = $props();

  /** An update takes this long only if its database is large or something is wrong. */
  const LONG_MS = 15 * 60_000;
  let silentSince = $state(0);
  let long = $state(false);

  // The app sees only this much of the update: it answers as the old version, then not at
  // all, and then as the new version.
  // A page that opened after the restart only sees that nothing newer is left.
  const isNew = $derived(
    (replaced !== "" && updates.installed !== replaced) ||
      (!updates.releases.length && !updates.problem),
  );
  const step = $derived(silentSince ? 1 : isNew ? 2 : 0);
  const steps = [
    "Get the new version, and check that it fits",
    "Save the data if needed, and restart",
    "Start the connections to the radios",
  ];

  onMount(() =>
    startPolling(async () => {
      try {
        // A restart can leave a request without an end.
        const next = await updatesApi.state(AbortSignal.timeout(20_000));
        silentSince = 0;
        long = false;
        if (next) updates = next;
        return next?.run?.state === "running" ? "again" : "done";
      } catch {
        silentSince ||= Date.now();
        long = Date.now() - silentSince > LONG_MS;
        // A steady pace, because the restart is expected.
        return "again";
      }
    }, 5_000),
  );
</script>

<section class="page-column" aria-labelledby="update-run">
  <h2 id="update-run">Updating BunnyUI</h2>
  <ol class="update-steps">
    {#each steps as text, index (text)}
      <li aria-current={index === step ? "step" : undefined}>
        {text}{index < step ? ": done" : ""}
      </li>
    {/each}
  </ol>
  <p role="status">
    {#if long}
      BunnyUI has not answered for 15 minutes. With a large database, it can
      take longer. If it does not come back, look at its computer.
    {:else if step === 1}
      BunnyUI does not answer while it restarts. This is normal, and the page
      waits for it.
    {:else}
      This usually takes a few minutes. You can leave this page.
    {/if}
  </p>
  {#if long}
    {#if updates.log}<p>
        The messages of the update are in {updates.log}.
      </p>{/if}
    {#if updates.command}
      <p>This command finishes the update, or says how to go back:</p>
      <CommandText command={updates.command} />
    {/if}
  {/if}
</section>
