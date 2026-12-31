<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import { ApiError, errorMessage } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import Button from "../../ui/Button.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import {
    type OwnerEnrollment,
    ownerApi,
    reasonText,
    SETTINGS,
    type Setting,
  } from "./owner";

  let {
    target,
    setting,
    canCommand,
  }: {
    target: string;
    setting: Setting;
    canCommand: boolean;
  } = $props();

  const words = $derived(SETTINGS[setting]);
  let access = $state.raw<OwnerEnrollment | null>(null);
  let busy = $state(false);
  let failure = $state("");
  const life = new AbortController();
  onDestroy(() => life.abort());
  const eligible = $derived(
    access?.qualified && access.source_id && !access.reason,
  );

  async function check(enabled?: boolean): Promise<void> {
    if (busy || life.signal.aborted) return;
    const current = access;
    const saving = enabled !== undefined;
    if (
      saving &&
      (!current ||
        !canCommand ||
        (enabled ? !eligible || current.enrolled : !current.enrolled))
    )
      return;
    const signal = AbortSignal.any([life.signal, AbortSignal.timeout(10_000)]);
    busy = true;
    failure = "";
    try {
      const result =
        saving && current
          ? await save(current, enabled, signal)
          : await ownerApi.enrollment(target, setting, signal);
      if (life.signal.aborted) return;
      if (result.target_id !== target)
        throw new ApiError(
          409,
          "target_mismatch",
          "These permissions belong to a different radio. Check access again.",
        );
      access = result;
    } catch (error) {
      if (!life.signal.aborted) {
        access = null;
        failure = errorMessage(error);
      }
    } finally {
      if (!life.signal.aborted) busy = false;
    }
  }

  async function save(
    current: OwnerEnrollment,
    enabled: boolean,
    signal: AbortSignal,
  ): Promise<OwnerEnrollment> {
    try {
      const result = await ownerApi.setEnrollment(
        target,
        setting,
        { enabled, revision: current.revision },
        signal,
      );
      if (
        result.enrolled !== enabled ||
        (enabled && result.source_id !== current.source_id)
      )
        throw new ApiError(
          409,
          "access_mismatch",
          "The saved access differs from your request. Check access again.",
        );
      return result;
    } catch (error) {
      if (!(
        error instanceof ApiError && error.code === "owner_enrollment_conflict"
      ))
        throw error;
      const latest = await ownerApi.enrollment(target, setting, signal);
      failure = reasonText(error.code);
      return latest;
    }
  }

  onMount(() => void check());
</script>

<p role="status">
  {busy
    ? "Checking access…"
    : access
      ? `${words.accessTitle} is ${access.enrolled ? "on" : "off"}.`
      : ""}
</p>
{#if failure}<p class="field-error" role="alert">{failure}</p>{/if}
{#if access}
  <FactRows
    facts={[
      { name: "Target ID", value: access.target_id },
      {
        name: "Connection",
        value: access.source_id
          ? access.source_name
            ? `${access.source_name} (${access.source_id})`
            : access.source_id
          : "No verified connection",
      },
    ]}
  />
  {#if access.reason}<p>{reasonText(access.reason)}</p>{/if}
  {#if access.enrolled || eligible}
    {#if canCommand}
      <p>Saving this permission sends no radio command.</p>
      <Button
        pending={busy}
        onclick={() => keepFocus(() => check(!access?.enrolled), [pageHeading])}
      >
        {access.enrolled ? words.remove : words.allow}
      </Button>
    {:else}
      <p>Changing this permission requires radio command access.</p>
    {/if}
  {/if}
{:else if failure && !busy}
  <Button onclick={() => keepFocus(() => check(), [pageHeading])}>
    Check access again
  </Button>
{/if}
