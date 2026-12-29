<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import { MutationKey } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import {
    type MqttSource,
    type SourceCheck,
    sourcesApi,
  } from "../../shared/sources-api";
  import Button from "../../ui/Button.svelte";

  import { checkText } from "./check-text";
  import { nativeIdentityError } from "./identity";
  import RadioIdField from "./RadioIdField.svelte";
  import { sourceError } from "./source-errors";

  // A change of the settings starts this component again, so a result never
  // stands beside settings that nobody checked.
  let { source }: { source: MqttSource } = $props();

  const WAIT_MS = 2000;
  const LOOKS = 30;
  let result = $state.raw<SourceCheck | null>(null);
  let checking = $state(false);
  let checkError = $state("");
  let radioId = $state("");
  let radioError = $state("");
  let watching = $state(false);
  let watched = $state("");
  const waits = $derived(result?.state === "queued");
  const checkKeys = new MutationKey();
  const watchKeys = new MutationKey();
  const controller = new AbortController();
  const { signal } = controller;
  onDestroy(() => controller.abort());

  async function check(): Promise<void> {
    if (checking) return;
    checking = true;
    checkError = "";
    try {
      if (!result || !waits) {
        result = null;
        result = await sourcesApi.createCheck(
          source.id,
          checkKeys.forBody([source.id, source.revision]),
          signal,
        );
        checkKeys.reset();
      }
      for (let look = 0; look < LOOKS && waits; look += 1) {
        await new Promise((resolve) => setTimeout(resolve, WAIT_MS));
        if (signal.aborted) return;
        result = await sourcesApi.check(result.id, signal);
      }
    } catch (failure) {
      if (!signal.aborted) checkError = sourceError(failure);
    } finally {
      checking = false;
    }
  }

  async function watch(): Promise<void> {
    if (watching) return;
    watched = "";
    radioError = nativeIdentityError(radioId);
    if (!radioError) {
      watching = true;
      const body = { native_id: radioId.trim().toLowerCase() };
      try {
        const { native_id } = await sourcesApi.enroll(
          source.id,
          body,
          watchKeys.forBody(body),
          signal,
        );
        watchKeys.reset();
        watched = `BunnyUI now lists ${native_id}. Its place appears when the server reports it.`;
        radioId = "";
      } catch (failure) {
        if (!signal.aborted) radioError = sourceError(failure);
      } finally {
        watching = false;
      }
    }
    if (radioError && !signal.aborted) {
      await tick();
      document.getElementById("server-watch")?.focus();
    }
  }
</script>

<section class="page-column" aria-labelledby="server-check-heading">
  <h2 id="server-check-heading">Test the server</h2>
  <p class="metadata">
    BunnyUI signs in once with the saved settings and asks for the topics. It
    stores nothing.
  </p>
  <div class="actions">
    <Button
      pending={checking}
      onclick={() => void keepFocus(check, [pageHeading])}
    >
      {waits && !checking ? "Look again" : "Test the connection"}
    </Button>
  </div>
  <p class="action-status" role="status">
    {result ? checkText(result, source.revision) : ""}
  </p>
  <p class="field-error" role="alert">{checkError}</p>
</section>
<section class="page-column" aria-labelledby="server-watch-heading">
  <h2 id="server-watch-heading">Watch a radio</h2>
  <form
    class="page-column"
    novalidate
    onsubmit={(event) => {
      event.preventDefault();
      void keepFocus(watch, [pageHeading]);
    }}
  >
    <RadioIdField
      id="server-watch"
      label="Radio ID"
      hint="Pick a radio by its name, or enter an ID such as !1234abcd."
      bind:value={radioId}
      maxlength={20}
      error={radioError}
    />
    <div class="actions">
      <Button type="submit" pending={watching}>Watch this radio</Button>
    </div>
    <p class="action-status" role="status">{watched}</p>
  </form>
</section>
