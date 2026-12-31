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
    ownerApi,
    type OwnerManagement,
    ownerRoot,
    type Setting,
    type SettingEditInput,
    type SettingManagement,
    type SettingPreview,
    type Submitted,
    TITLES,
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
  const accessHref = (item: Setting) =>
    `${home}/access${item === "name" ? "" : `/${item}`}`;
  let overview = $state.raw<OwnerManagement | null>(null);
  let info = $state.raw<SettingManagement | null>(null);
  let preview = $state.raw<SettingPreview | null>(null);
  let changed = $state("");
  let typed = $state("");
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
  const form = $derived(info?.form);
  const confirmed = $derived(
    !form?.confirm || typed.trim().toLowerCase() === form.confirm.toLowerCase(),
  );
  const reading = $derived(info?.reading);
  const blocked = $derived(reading?.blocked);
  const expiresAt = $derived(
    reading ? Math.min(Date.parse(reading.read_at), Date.now()) + 300_000 : 0,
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
    info = overview = null;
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
    info = overview = null;
    preview = null;
    changed = "";
    fieldError = "";
    failure = "";
    busy = false;
    const saved = page
      ? ownerApi.management(radio, shown, signal)
      : ownerApi.overview(radio, signal);
    saved
      .then((result) => {
        if (signal.aborted) return;
        if (result.target_id !== radio)
          throw new ApiError(
            409,
            "target_mismatch",
            "BunnyUI could not match these settings to the selected radio.",
          );
        if ("form" in result) {
          info = result;
          changed = String(result.reading?.value ?? "");
        } else overview = result;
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
      !reading ||
      blocked ||
      busy ||
      !stillFresh()
    )
      return;
    const edit: SettingEditInput = {
      source_id: info.source_id,
      revision: reading.revision,
      value: typeof reading.value === "number" ? Number(changed) : changed,
    };
    const controller = active;
    if (!controller) return;
    busy = true;
    failure = fieldError = "";
    try {
      const answer = await ownerApi.preview(
        target,
        setting,
        edit,
        AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
      );
      if (controller.signal.aborted || !permitted || !stillFresh()) return;
      if (
        answer.target_id !== target ||
        answer.source_id !== edit.source_id ||
        answer.revision !== edit.revision ||
        answer.after !== edit.value ||
        answer.before !== reading.value
      ) {
        failure =
          "The saved setting or connection changed. Reload saved settings before editing.";
        info = null;
        return;
      }
      typed = "";
      preview = answer;
    } catch (error) {
      if (!controller.signal.aborted) {
        // The server knows the limits of each setting, so its refusal belongs to the field.
        if (error instanceof ApiError && error.status === 422)
          fieldError = errorMessage(error);
        else failure = errorMessage(error);
        if (error instanceof ApiError && error.status === 409) info = null;
      }
    } finally {
      if (!controller.signal.aborted) busy = false;
    }
    if (fieldError) {
      await tick();
      (field ?? picker)?.focus();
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
        ? {
            source_id: reviewed.source_id,
            revision: reviewed.revision,
            value: reviewed.after,
            ...(form?.confirm && { confirmation: typed }),
          }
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
      setting,
      changes: action === "changes",
    };
    onvisit(`${home}/activity/pending/${key}`);
  }
</script>

{#snippet liveOnly()}
  <p>This view came from a paused or historical selection.</p>
  <LinkButton href={home} {onnavigate}>Open live radio details</LinkButton>
{/snippet}

{#snippet latest(id: string | null)}
  {#if id}
    <p>
      <LinkButton
        href={viewHref(`/activity/${encodeURIComponent(id)}`)}
        {onnavigate}
      >
        Latest activity
      </LinkButton>
    </p>
  {/if}
{/snippet}

{#snippet choicePicker(attributes: HTMLInputAttributes)}
  <select
    id={attributes.id}
    disabled={attributes.disabled}
    aria-invalid={attributes["aria-invalid"]}
    aria-describedby={attributes["aria-describedby"]}
    bind:value={changed}
    bind:this={picker}
  >
    {#each form?.choices as choice (choice.value)}
      <option value={String(choice.value)}>{choice.label}</option>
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
{:else if overview}
  {#if overview.settings.length}
    <FactRows
      facts={overview.settings.map(({ setting, text }) => ({
        name: TITLES[setting],
        value: text,
      }))}
    />
    <div class="actions">
      {#each overview.settings as item (item.setting)}
        <LinkButton href={viewHref(`/settings/${item.setting}`)} {onnavigate}>
          {TITLES[item.setting]}
        </LinkButton>
        {#if !held}
          <LinkButton href={accessHref(item.setting)} {onnavigate}>
            {TITLES[item.setting]} access
          </LinkButton>
        {/if}
      {/each}
    </div>
  {:else}
    <FactRows facts={[{ name: "Management", value: "Observation only" }]} />
    <p class="metadata">{overview.explanation}</p>
  {/if}
  {@render latest(overview.last_operation_id)}
  {#if held}{@render liveOnly()}{/if}
{:else if !info || !form}
  <p class="field-error" role="alert">
    {failure || "Saved settings are unavailable."}
  </p>
  <Button onclick={() => refresh++}>Reload saved settings</Button>
{:else}
  <FactRows
    facts={[
      { name: "Target ID", value: target },
      { name: "Connection", value: source },
      { name: form.saved, value: reading?.text ?? "No saved read" },
      ...(reading
        ? [{ name: "Settings read", value: dateTime(reading.read_at) }]
        : []),
    ]}
  />
  {#if blocked}<p>{blocked}</p>{/if}
  {#if sent}
    <p>Check the last request before starting another one.</p>
    <LinkButton href={viewHref(`/activity/pending/${sent.key}`)} {onnavigate}>
      Check last request
    </LinkButton>
  {:else if !info.available}
    <p>{info.explanation}</p>
  {:else if !canCommand}<p>
      This account can view saved settings. A live request needs permission to
      use the radio.
    </p>
  {:else if held}{@render liveOnly()}
  {:else}
    <div class="actions">
      <Button disabled={busy} onclick={() => submit("reads")}>
        {form.read}
      </Button>
    </div>
    {#if reading && !blocked && fresh}
      <form
        class="page-column"
        onsubmit={(event) => {
          event.preventDefault();
          void review();
        }}
      >
        <Field
          id={`owner-${setting}`}
          label={form.label}
          hint={form.hint}
          bind:value={changed}
          bind:inputElement={field}
          error={fieldError}
          disabled={busy}
          control={form.choices.length ? choicePicker : undefined}
        />
        <div>
          <Button type="submit" variant="primary" pending={busy}>
            Review changes
          </Button>
        </div>
      </form>
    {:else if reading && !blocked}<p>
        Read this setting again before editing. A change needs a reading from
        the last five minutes.
      </p>{/if}
  {/if}
  {#if failure}<p class="field-error" role="alert">{failure}</p>{/if}
  {@render latest(info.last_operation_id)}
{/if}
<ConfirmDialog
  open={!!preview && permitted && fresh}
  title={form?.review ?? ""}
  description={form?.effect ?? ""}
  action={form?.apply ?? ""}
  variant={form?.confirm ? "danger" : "primary"}
  canConfirm={confirmed}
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
        ...(reading
          ? [{ name: "Settings read", value: dateTime(reading.read_at) }]
          : []),
        { name: "Connection", value: `${source} (${preview.source_id})` },
        { name: "Current value", value: preview.before_text },
        { name: "New value", value: preview.after_text },
      ]}
    />
    {#if form?.confirm}<div class="page-column">
        <p>{form.recovery}</p>
        <Field
          id="owner-confirm"
          label={`Type ${form.confirm} to confirm`}
          hint="These are the last four characters of the radio’s ID."
          autocomplete="off"
          maxlength={32}
          bind:value={typed}
        />
      </div>{/if}
  {/if}
</ConfirmDialog>
