<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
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
    nameError,
    ownerApi,
    ownerRoot,
    type OwnerManagement,
    type OwnerPreview,
    type Rename,
    type Submitted,
    reasonText,
  } from "./owner";
  import NameAccess from "./NameAccess.svelte";
  import OwnerReceipt from "./OwnerReceipt.svelte";

  let {
    target,
    radio,
    section,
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
    receipt: string;
    byKey: boolean;
    canCommand: boolean;
    held: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (href: string) => void;
  } = $props();
  const home = $derived(fleetHref(target));
  const viewHref = (subpath: string) => fleetViewHref(home + subpath, held);
  let info = $state.raw<OwnerManagement | null>(null);
  let preview = $state.raw<OwnerPreview | null>(null);
  let changed = $state("");
  let failure = $state("");
  let fieldError = $state("");
  let loading = $state(false);
  let busy = $state(false);
  let denied = $state(false);
  let refresh = $state(0);
  let sent = $state.raw<Submitted | null>(null);
  let field = $state<HTMLInputElement>();
  let active: AbortController | null = null;
  const life = new AbortController();
  onDestroy(() => life.abort());
  const permitted = $derived(canCommand && !held && !denied);
  const snapshot = $derived(info?.snapshot);
  const renameBlocked = $derived(snapshot?.rename_blocked_reason);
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
      .management(radio, signal)
      .then((result) => {
        if (signal.aborted) return;
        if (result.target_id !== radio)
          throw new ApiError(
            409,
            "target_mismatch",
            "BunnyUI could not match these settings to the selected radio.",
          );
        info = result;
        changed = result.snapshot?.long_name ?? "";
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
      renameBlocked ||
      busy ||
      !stillFresh()
    )
      return;
    fieldError =
      nameError(changed) ||
      (changed === snapshot.long_name ? "Enter a different name." : "");
    if (fieldError) {
      await tick();
      field?.focus();
      return;
    }
    const body: Rename = {
      source_id: info.source_id,
      revision: snapshot.revision,
      long_name: changed,
    };
    const controller = active;
    if (!controller) return;
    busy = true;
    failure = "";
    try {
      const answer = await ownerApi.preview(
        target,
        body,
        AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
      );
      if (controller.signal.aborted || !permitted || !stillFresh()) return;
      if (
        answer.target_id !== target ||
        answer.source_id !== body.source_id ||
        answer.revision !== body.revision ||
        answer.after !== body.long_name ||
        answer.before !== snapshot.long_name
      ) {
        failure =
          "The saved name or connection changed. Reload saved settings before editing.";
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
    if (action === "changes" && (!reviewed || renameBlocked || !stillFresh())) {
      preview = null;
      fresh = false;
      return;
    }
    const body =
      action === "changes" && reviewed
        ? {
            source_id: reviewed.source_id,
            revision: reviewed.revision,
            long_name: reviewed.after,
          }
        : { source_id: info.source_id };
    busy = true;
    preview = null;
    const key = crypto.randomUUID();
    const result = ownerApi
      .submit(
        target,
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
      action: action === "reads" ? "read" : "rename",
    };
    onvisit(`${home}/activity/pending/${key}`);
  }
</script>

{#if denied}
  <AccessDenied>
    Access to this radio's settings changed. Check your account before
    continuing.
  </AccessDenied>
{:else if section === "access"}
  {#if held}
    <p>This view came from a paused or historical selection.</p>
    <LinkButton href={home} {onnavigate}>Open live radio details</LinkButton>
  {:else}
    <NameAccess {target} {canCommand} />
  {/if}
{:else if section === "activity"}
  {#key `${byKey}:${receipt}`}
    <OwnerReceipt
      {target}
      nameHref={viewHref("/settings/name")}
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
            ? "Observation only"
            : !permitted
              ? "Saved settings only"
              : renameBlocked
                ? "Radio name is read-only"
                : "Radio name available",
        },
      ]}
    />
    {#if info.available || snapshot}
      <LinkButton href={viewHref("/settings/name")} {onnavigate}>
        Radio name
      </LinkButton>
    {:else if info.reason}<p class="metadata">{reasonText(info.reason)}</p>{/if}
  {:else}
    <FactRows
      facts={[
        { name: "Target ID", value: target },
        { name: "Connection", value: source },
        {
          name: "Saved long name",
          value: snapshot?.long_name ?? "No saved name",
        },
        {
          name: "Settings read",
          value: snapshot ? dateTime(snapshot.read_at) : "No saved read",
        },
      ]}
    />
    {#if renameBlocked}<p>{reasonText(renameBlocked)}</p>{/if}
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
    {:else if held}<p>This view came from a paused or historical selection.</p>
      <LinkButton href={home} {onnavigate}>Open live radio details</LinkButton>
    {:else}
      <div class="actions">
        <Button disabled={busy} onclick={() => submit("reads")}>
          Read name from radio
        </Button>
      </div>
      {#if snapshot && !renameBlocked && fresh}
        <form
          class="page-column"
          onsubmit={(event) => {
            event.preventDefault();
            void review();
          }}
        >
          <Field
            id="owner-long-name"
            label="Long name"
            hint="Use up to 24 UTF-8 bytes. Some letters take more than one byte."
            bind:value={changed}
            bind:inputElement={field}
            error={fieldError}
            disabled={busy}
          />
          <div>
            <Button type="submit" variant="primary" pending={busy}>
              Review changes
            </Button>
          </div>
        </form>
      {:else if snapshot && !renameBlocked}<p>
          Read the name again before editing. A change needs a reading from the
          last five minutes.
        </p>{/if}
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
{#if !denied && !held && !section}
  <LinkButton href={home + "/access"} {onnavigate}>
    Radio name access
  </LinkButton>
{/if}
<ConfirmDialog
  open={!!preview && permitted && fresh}
  title="Change the radio name?"
  description="The radio may announce its new name to the mesh. BunnyUI reads the name back to check the change."
  action="Apply name change"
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
        { name: "Current name", value: preview.before },
        { name: "New name", value: preview.after },
      ]}
    />{/if}
</ConfirmDialog>
