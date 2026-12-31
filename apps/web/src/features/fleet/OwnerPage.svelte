<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import type { HTMLInputAttributes } from "svelte/elements";
  import type { FleetRadio } from "../../../../../contracts/foundation-client/types.gen";
  import { ApiError, errorMessage, onPermissionDenied } from "../../shared/api";
  import { dateTime, protocolName } from "../../shared/format";
  import { pageHeading, restoreFocusToHeading } from "../../shared/focus";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import Field from "../../ui/Field.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import { fleetHref, fleetViewHref } from "../../shared/navigation";
  import {
    editBody,
    nameError,
    ownerApi,
    ownerRoot,
    type Preview,
    type Setting,
    SETTINGS,
    type SettingInfo,
    type Submitted,
    reasonText,
    TIMEOUTS,
    timeoutText,
    valueText,
  } from "./owner";
  import OwnerReceipt from "./OwnerReceipt.svelte";
  import SettingAccess from "./SettingAccess.svelte";

  let {
    target,
    radio,
    section,
    setting,
    receipt,
    byKey,
    canCommand,
    held,
    onnavigate,
    onvisit,
  }: {
    target: string;
    radio: FleetRadio | null;
    section: string;
    setting: Setting;
    receipt: string;
    byKey: boolean;
    canCommand: boolean;
    held: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (href: string) => void;
  } = $props();
  const home = $derived(fleetHref(target));
  const viewHref = (subpath: string) => fleetViewHref(home + subpath, held);
  const words = $derived(SETTINGS[setting]);
  let info = $state.raw<SettingInfo | null>(null);
  let preview = $state.raw<Preview | null>(null);
  let changed = $state("");
  let failure = $state("");
  let fieldError = $state("");
  let loading = $state(false);
  let busy = $state(false);
  let denied = $state(false);
  let refresh = $state(0);
  let sent = $state.raw<Submitted | null>(null);
  let field = $state<HTMLInputElement>();
  let picker = $state<HTMLSelectElement>();
  let active: AbortController | null = null;
  const life = new AbortController();
  onDestroy(() => life.abort());
  const permitted = $derived(canCommand && !held && !denied);
  const snapshot = $derived(info?.snapshot);
  const blocked = $derived(snapshot?.blocked);
  const usual = $derived(info?.default_seconds);
  /** The saved timeout stays in the list when it is not one of the choices. */
  const timeouts = $derived(
    [...new Set([...TIMEOUTS, Number(snapshot?.value ?? 0)])].sort(
      (a, b) => a - b,
    ),
  );
  const expiresAt = $derived(
    snapshot ? Math.min(Date.parse(snapshot.read_at), Date.now()) + 300_000 : 0,
  );
  let fresh = $state(false);

  function stillFresh(): boolean {
    return expiresAt > Date.now();
  }

  $effect(() => {
    const current = stillFresh();
    fresh = current;
    if (!current) return;
    const timer = setTimeout(() => {
      fresh = false;
      preview = null;
      void restoreFocusToHeading();
    }, expiresAt - Date.now());
    return () => clearTimeout(timer);
  });
  const source = $derived(info?.source_name ?? info?.source_id ?? "Unknown");

  $effect(() => {
    if (!permitted) preview = null;
  });

  function forget(): void {
    denied = true;
    active?.abort();
    info = null;
    preview = null;
    changed = "";
    sent = null;
    void restoreFocusToHeading();
  }

  $effect(() =>
    onPermissionDenied((_error, path) => {
      if (
        path.startsWith(ownerRoot(target)) ||
        path.startsWith("/management/operations/")
      )
        untrack(forget);
    }),
  );

  $effect(() => {
    const page = section;
    const shown = setting;
    const radio = target;
    void refresh;
    if (denied || page === "activity" || page === "access") return;
    const controller = new AbortController();
    active = controller;
    const signal = AbortSignal.any([
      controller.signal,
      AbortSignal.timeout(10_000),
    ]);
    loading = true;
    info = null;
    preview = null;
    changed = "";
    fieldError = "";
    failure = "";
    busy = false;
    ownerApi
      .management(radio, shown, signal)
      .then((result) => {
        if (signal.aborted) return;
        if (result.target_id !== radio)
          throw new ApiError(
            409,
            "target_mismatch",
            "BunnyUI could not match these settings to the selected radio.",
          );
        info = result;
        changed = String(result.snapshot?.value ?? "");
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) failure = errorMessage(error);
      })
      .finally(() => {
        if (!controller.signal.aborted) loading = false;
      });
    return () => {
      controller.abort();
    };
  });

  async function review(): Promise<void> {
    if (
      !permitted ||
      !info?.available ||
      !info.source_id ||
      !snapshot ||
      blocked ||
      busy ||
      !stillFresh()
    )
      return;
    const value = setting === "name" ? changed : Number(changed);
    fieldError =
      typeof value === "string" && nameError(value)
        ? nameError(value)
        : value === snapshot.value
          ? setting === "name"
            ? "Enter a different name."
            : "Choose a different timeout."
          : "";
    if (fieldError) {
      await tick();
      (field ?? picker)?.focus();
      return;
    }
    const source_id = info.source_id;
    const { revision } = snapshot;
    const controller = active;
    if (!controller) return;
    busy = true;
    failure = "";
    try {
      const answer = await ownerApi.preview(
        target,
        setting,
        editBody(source_id, revision, value),
        AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
      );
      if (controller.signal.aborted || !permitted || !stillFresh()) return;
      if (
        answer.target_id !== target ||
        answer.source_id !== source_id ||
        answer.revision !== revision ||
        answer.after !== value ||
        answer.before !== snapshot.value
      ) {
        failure =
          "The saved setting or connection changed. Reload saved settings before editing.";
        info = null;
        return;
      }
      preview = answer;
    } catch (error) {
      if (!controller.signal.aborted) {
        failure = errorMessage(error);
        if (error instanceof ApiError && error.status === 409) info = null;
      }
    } finally {
      if (!controller.signal.aborted) busy = false;
    }
  }

  function submit(action: "reads" | "changes"): void {
    if (!permitted || !info?.available || !info.source_id || busy) return;
    const reviewed = preview;
    if (action === "changes" && (!reviewed || blocked || !stillFresh())) {
      preview = null;
      fresh = false;
      return;
    }
    const body =
      action === "changes" && reviewed
        ? editBody(reviewed.source_id, reviewed.revision, reviewed.after)
        : { source_id: info.source_id };
    busy = true;
    preview = null;
    const key = crypto.randomUUID();
    const result = ownerApi
      .submit(
        target,
        setting,
        action,
        body,
        key,
        AbortSignal.any([life.signal, AbortSignal.timeout(15_000)]),
      )
      .then(
        (operation) => ({ operation }),
        (error: unknown) => ({ error }),
      );
    sent = {
      key,
      result,
      source: body.source_id,
      action:
        setting === "name"
          ? action === "reads"
            ? "read"
            : "rename"
          : action === "reads"
            ? "display_read"
            : "display_change",
    };
    onvisit(`${home}/activity/pending/${key}`);
  }
</script>

{#snippet liveOnly()}
  <p>This view came from a paused or historical selection.</p>
  <LinkButton href={home} {onnavigate}>Open live radio details</LinkButton>
{/snippet}

{#snippet settingLink(item: Setting)}
  <LinkButton href={viewHref(SETTINGS[item].page)} {onnavigate}>
    {SETTINGS[item].title}
  </LinkButton>
{/snippet}

{#snippet accessLink(item: Setting)}
  <LinkButton href={home + SETTINGS[item].access} {onnavigate}>
    {SETTINGS[item].accessTitle}
  </LinkButton>
{/snippet}

{#snippet timeoutPicker(attributes: HTMLInputAttributes)}
  <select
    id={attributes.id}
    disabled={attributes.disabled}
    aria-invalid={attributes["aria-invalid"]}
    aria-describedby={attributes["aria-describedby"]}
    bind:value={changed}
    bind:this={picker}
  >
    {#each timeouts as seconds (seconds)}
      <option value={String(seconds)}>{timeoutText(seconds, usual)}</option>
    {/each}
  </select>
{/snippet}

{#if denied}
  <AccessDenied>
    Access to this radio's settings changed. Check your account before
    continuing.
  </AccessDenied>
{:else if section === "access"}
  {#if held}{@render liveOnly()}{:else}
    {#key setting}<SettingAccess {target} {setting} {canCommand} />{/key}
  {/if}
{:else if section === "activity"}
  {#key `${byKey}:${receipt}`}
    <OwnerReceipt
      {target}
      href={viewHref}
      ref={receipt}
      {byKey}
      {sent}
      canCancel={permitted}
      onsettled={(key) => {
        if (sent?.key === key) sent = null;
      }}
      {onnavigate}
    />
  {/key}
{:else if loading}<p role="status">Reading saved settings…</p>
{:else if !info}
  <p class="field-error" role="alert">
    {failure || "Saved settings are unavailable."}
  </p>
  <Button onclick={() => refresh++}>Reload saved settings</Button>
{:else}
  {#if !section}
    <FactRows
      facts={[
        {
          name: "Settings read",
          value: snapshot ? dateTime(snapshot.read_at) : "No saved read",
        },
        {
          name: "Management",
          value: !info.available
            ? info.display_offered
              ? "Display timeout available"
              : "Observation only"
            : !permitted
              ? "Saved settings only"
              : blocked
                ? "Radio name is read-only"
                : "Radio name available",
        },
      ]}
    />
    {#if info.available || snapshot}
      {@render settingLink("name")}
    {:else if info.reason}<p class="metadata">{reasonText(info.reason)}</p>{/if}
    {#if info.display_offered}{@render settingLink("display")}{/if}
  {:else}
    <FactRows
      facts={[
        { name: "Target ID", value: target },
        { name: "Connection", value: source },
        {
          name: words.saved,
          value: snapshot ? valueText(snapshot.value, usual) : words.none,
        },
        {
          name: "Settings read",
          value: snapshot ? dateTime(snapshot.read_at) : "No saved read",
        },
      ]}
    />
    {#if blocked}<p>{reasonText(blocked)}</p>{/if}
    {#if sent}
      <p>Check the last request before starting another one.</p>
      <LinkButton href={viewHref(`/activity/pending/${sent.key}`)} {onnavigate}>
        Check last request
      </LinkButton>
    {:else if !info.available}
      <p>{reasonText(info.reason)}</p>
    {:else if !canCommand}<p>
        This account can view saved settings. A live request needs permission to
        use the radio.
      </p>
    {:else if held}{@render liveOnly()}
    {:else}
      <div class="actions">
        <Button disabled={busy} onclick={() => submit("reads")}>
          {words.read}
        </Button>
      </div>
      {#if snapshot && !blocked && fresh}
        <form
          class="page-column"
          onsubmit={(event) => {
            event.preventDefault();
            void review();
          }}
        >
          <Field
            id={`owner-${setting}`}
            label={setting === "name"
              ? "Long name"
              : "Turn the display off after"}
            hint={setting === "name"
              ? "Use up to 24 UTF-8 bytes. Some letters take more than one byte."
              : "A new timeout restarts the radio."}
            bind:value={changed}
            bind:inputElement={field}
            error={fieldError}
            disabled={busy}
            control={setting === "name" ? undefined : timeoutPicker}
          />
          <div>
            <Button type="submit" variant="primary" pending={busy}>
              Review changes
            </Button>
          </div>
        </form>
      {:else if snapshot && !blocked}<p>{words.again}</p>{/if}
    {/if}
    {#if failure}<p class="field-error" role="alert">{failure}</p>{/if}
  {/if}
  {#if info.last_operation_id}
    <p>
      <LinkButton
        href={viewHref(
          "/activity/" + encodeURIComponent(info.last_operation_id),
        )}
        {onnavigate}
      >
        Latest activity
      </LinkButton>
    </p>
  {/if}
{/if}
{#if !denied && !section}
  {#if held}{@render liveOnly()}{:else}
    {@render accessLink("name")}
    {#if info?.display_offered}{@render accessLink("display")}{/if}
  {/if}
{/if}
<ConfirmDialog
  open={!!preview && permitted && fresh}
  title={words.review}
  description={words.effect}
  action={words.apply}
  variant="primary"
  focusFallback={pageHeading}
  onconfirm={() => submit("changes")}
  oncancel={() => {
    preview = null;
  }}
>
  {#if preview}<FactRows
      facts={[
        { name: "Radio", value: radio ? `${radio.name} (${target})` : target },
        ...(radio
          ? [
              {
                name: "Mesh group",
                value: `${protocolName(radio.protocol)} · ${radio.network_id}`,
              },
            ]
          : []),
        ...(snapshot
          ? [{ name: "Settings read", value: dateTime(snapshot.read_at) }]
          : []),
        { name: "Connection", value: `${source} (${preview.source_id})` },
        { name: words.current, value: valueText(preview.before, usual) },
        { name: words.next, value: valueText(preview.after, usual) },
      ]}
    />{/if}
</ConfirmDialog>
