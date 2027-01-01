<script lang="ts">
  import { onMount } from "svelte";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { shortTime } from "../../shared/format";
  import {
    type UpdateSettingsInput,
    type UpdateState,
    updatesApi,
  } from "../../shared/updates-api";
  import Button from "../../ui/Button.svelte";
  import CopyButton from "../../ui/CopyButton.svelte";
  import { releaseNotes } from "./release-notes";

  let {
    updates = $bindable(),
  }: {
    /** The shell shows a badge from the same state. */
    updates: UpdateState | null;
  } = $props();

  let working = $state(true);
  let error = $state("");

  const newest = $derived(updates?.releases[0]);
  const skipped = $derived(newest && !updates?.notice);

  async function run(action: () => Promise<UpdateState | null>): Promise<void> {
    working = true;
    error = "";
    try {
      updates = await action();
    } catch (failure) {
      if (!isUnauthorized(failure)) error = errorMessage(failure);
      // The next press applies to what is stored now.
      updates = await updatesApi.state().catch(() => updates);
    } finally {
      working = false;
    }
  }

  const load = () => void run(updatesApi.state);

  function save(change: Partial<UpdateSettingsInput>): void {
    if (!updates || working) return;
    const { revision, check_enabled, skipped_version } = updates;
    void run(() =>
      updatesApi.save({ revision, check_enabled, skipped_version, ...change }),
    );
  }

  onMount(load);
</script>

<div class="page-column page-parts">
  <h1 id="page-heading" tabindex="-1">Updates</h1>
  {#if updates}
    <div>
      <p role="status">
        {#if newest}
          {skipped ? "You skipped" : ""}
          <strong>BunnyUI {newest.version}</strong>{skipped
            ? ". You get a notice again for the next version."
            : " is available."}
        {:else if updates.check_enabled && updates.checked_at && !updates.problem}
          You have the newest version.
        {/if}
      </p>
      <p class="metadata">
        Installed: {updates.installed}{updates.local_build
          ? ", built from source"
          : ""}{updates.checked_at
          ? `. Last checked: ${shortTime(updates.checked_at, new Date(), true)}`
          : ""}
      </p>
    </div>
    {#if updates.problem}<p>
        BunnyUI could not get the list of versions from GitHub. It tries again
        later.
      </p>{/if}
  {:else if working}<p class="metadata" role="status">Loading…</p>
  {:else if error}<div>
      <Button onclick={load}>Try again</Button>
    </div>{:else}<p>
      This BunnyUI shows made-up radios and has no updates.
    </p>{/if}
  <p class="field-error" role="alert">{error}</p>
  {#if updates}
    {#if newest}
      <div>
        <Button
          onclick={() =>
            save({ skipped_version: skipped ? null : newest.version })}
        >
          {skipped ? "Show it again" : "Skip this version"}
        </Button>
      </div>
      <section class="page-column">
        <h2>How to update</h2>
        {#if updates.command}
          <p>Run this command on the computer that runs BunnyUI.</p>
          <pre class="code-block">{updates.command}</pre>
          <div>
            <CopyButton text={updates.command} what="Command">Copy</CopyButton>
          </div>
        {:else}
          <p>
            This BunnyUI was not started with its installer. Update it the way
            you installed it.
          </p>
        {/if}
      </section>
      <section class="page-column">
        <h2>What changed</h2>
        {#each updates.releases as { version, url, published_at, notes } (version)}
          <article class="page-column">
            <h3>
              <a href={url} target="_blank" rel="noreferrer">{version}</a>, {shortTime(
                published_at,
                new Date(),
              )}
            </h3>
            <div
              class="release-notes"
              {@attach releaseNotes(notes.blocks)}
            ></div>
            {#if notes.cut}<p>The rest of these notes is on GitHub.</p>{/if}
          </article>
        {/each}
      </section>
    {/if}
    <section class="page-column">
      <label class="ui-switch">
        <strong>Look for new versions</strong>
        <input
          type="checkbox"
          role="switch"
          checked={updates.check_enabled}
          aria-describedby="update-check"
          aria-busy={working || undefined}
          onchange={({ currentTarget }) => {
            const on = currentTarget.checked;
            // The switch follows the server.
            currentTarget.checked = !on;
            save({ check_enabled: on });
          }}
        />
      </label>
      <p class="metadata" id="update-check">
        BunnyUI then asks GitHub for the list of versions, at most every 6
        hours. GitHub sees your internet address, and nothing about your mesh.
        <a
          href="https://github.com/NearlCrews/bunny-ui/releases"
          target="_blank"
          rel="noreferrer"
        >
          All versions on GitHub
        </a>
      </p>
    </section>
  {/if}
</div>
