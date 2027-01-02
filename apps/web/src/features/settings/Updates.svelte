<script lang="ts">
  import { onMount } from "svelte";
  import { pageHeading } from "../../shared/focus";
  import { errorMessage, isUnauthorized } from "../../shared/api";
  import { shortTime } from "../../shared/format";
  import {
    type UpdateSettingsInput,
    type UpdateState,
    updatesApi,
  } from "../../shared/updates-api";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Notice from "../../ui/Notice.svelte";
  import CommandText from "./CommandText.svelte";
  import { releaseNotes } from "./release-notes";
  import UpdateRun from "./UpdateRun.svelte";

  let {
    updates = $bindable(),
  }: {
    /** The shell shows a badge from the same state. */
    updates: UpdateState | null;
  } = $props();

  let working = $state(true);
  let error = $state("");
  let asking = $state(false);
  /** The version that ran when this page first saw the update. */
  let replaced = $state("");
  let seen = "";
  /** A page that opened later cannot know whether the update changed the version. */
  let pressed = $state(false);

  const newest = $derived(updates?.releases[0]);
  const run = $derived(updates?.run);
  const running = $derived(run?.state === "running");
  const skipped = $derived(newest && !updates?.notice);

  async function call(
    action: () => Promise<UpdateState | null>,
  ): Promise<void> {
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

  const load = () => void call(updatesApi.state);

  function save(change: Partial<UpdateSettingsInput>): void {
    if (!updates || working) return;
    const { revision, check_enabled, skipped_version } = updates;
    void call(() =>
      updatesApi.save({ revision, check_enabled, skipped_version, ...change }),
    );
  }

  async function start(): Promise<void> {
    if (!updates || !newest || working) return;
    const { version } = newest;
    await call(() => updatesApi.start(version));
    pressed = !error;
    asking = false;
  }

  // The new version answers without a word about the update, so remember what ran before.
  $effect(() => {
    if (!updates || !run || !running || run.started_at === seen) return;
    seen = run.started_at;
    replaced = updates.installed;
  });

  onMount(load);
</script>

<div class="page-column page-parts">
  <h1 id="page-heading" tabindex="-1">Updates</h1>
  {#if updates && running}
    <UpdateRun bind:updates {replaced} />
  {:else if updates}
    {#if replaced && !run && (pressed || updates.installed !== replaced)}
      <Notice
        title={updates.installed === replaced
          ? `This is still BunnyUI ${replaced}`
          : `BunnyUI ${updates.installed} is running`}
      >
        <div class="page-column">
          {#if updates.installed === replaced}
            <p>
              The update ended, but found no newer version to install. Try again
              later.
            </p>
          {:else}
            <p>This page is still from the version before.</p>
            <div>
              <Button variant="primary" onclick={() => location.reload()}>
                Load the new version
              </Button>
            </div>
          {/if}
        </div>
      </Notice>
    {:else if run}
      <Notice
        tone="error"
        title={run.returned
          ? "The update did not work"
          : "The update did not finish"}
      >
        <div class="page-column">
          <p>
            {run.returned
              ? `BunnyUI went back to ${updates.installed}. Nothing was lost.`
              : (run.reason ?? "The messages say why.")}
          </p>
          {#if run.back}
            <p>
              To return to the version from before, run this command on the
              computer that runs BunnyUI:
            </p>
            <CommandText command={run.back} />
          {/if}
          <p class="metadata">
            Started: {shortTime(run.started_at, new Date(), true)}{updates.log
              ? `. Messages: ${updates.log}`
              : ""}
          </p>
        </div>
      </Notice>
    {/if}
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
  {:else if working && !updates}<p class="metadata" role="status">Loading…</p>
  {:else if error}<div>
      <Button onclick={load}>Try again</Button>
    </div>{:else}<p>
      This BunnyUI shows made-up radios and has no updates.
    </p>{/if}
  <p class="field-error" role="alert">{asking ? "" : error}</p>
  {#if updates && !running}
    {#if newest}
      <div class="update-actions">
        {#if updates.button}
          <Button
            variant="primary"
            data-update-start
            onclick={() => {
              error = "";
              asking = true;
            }}
          >
            Update
          </Button>
        {/if}
        <Button
          onclick={() =>
            save({ skipped_version: skipped ? null : newest.version })}
        >
          {skipped ? "Show it again" : "Skip this version"}
        </Button>
      </div>
      {#if !updates.button}
        <section class="page-column">
          <h2>How to update</h2>
          {#if updates.command}
            <p>Run this command on the computer that runs BunnyUI.</p>
            <CommandText command={updates.command} />
            {#if !updates.local_build}<p class="metadata">
                To get a button for this here, start BunnyUI once with the
                option <code>--update-button</code>.
              </p>{/if}
          {:else}
            <p>
              If you installed BunnyUI with its installer, run
              <code>./deploy/compose.sh update</code> in the folder of BunnyUI. Otherwise,
              update it the way you installed it.
            </p>
          {/if}
        </section>
      {/if}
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

<ConfirmDialog
  open={asking}
  title={`Update to BunnyUI ${newest?.version}?`}
  description="BunnyUI saves its data if needed, and restarts. This usually takes a few minutes, and radios connect again afterward. If the new version does not start, BunnyUI goes back to the one you have."
  action="Update"
  variant="primary"
  pending={working}
  focusTarget={() => document.querySelector<HTMLElement>("[data-update-start]")}
  focusFallback={pageHeading}
  onconfirm={() => void start()}
  oncancel={() => (asking = false)}
>
  <p class="update-caution">
    First finish text that you have not sent, in every open tab. If you just
    changed a radio or sent something, wait for its result.
  </p>
</ConfirmDialog>
