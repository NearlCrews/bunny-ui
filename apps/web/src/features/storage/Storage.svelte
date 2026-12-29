<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import {
    errorMessage,
    isPermissionDenied,
    isRevisionConflict,
    isUnauthorized,
    mayHaveArrived,
    MutationKey,
    onPermissionDenied,
  } from "../../shared/api";
  import {
    elementById,
    keepFocus,
    pageHeading,
    restoreFocusToHeading,
  } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import Field from "../../ui/Field.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { storageApi } from "./api";
  import type {
    StorageConfiguration,
    StoragePolicyUpdate,
    StorageStatus,
    SummaryQueryParams,
  } from "./contracts";
  import {
    DETAIL_DAYS,
    limitEffect,
    parseGigabytes,
    pressureNotice,
    toGigabytes,
    usageSentence,
    usedBytes,
  } from "./format";
  import HistoryStatistics from "./HistoryStatistics.svelte";
  import StorageDetails from "./StorageDetails.svelte";
  import StorageExports from "./StorageExports.svelte";

  let {
    onexpired,
    permissions = [],
    permissionRevision = 0,
    onrecheck,
  }: {
    onexpired: () => void;
    permissions?: string[];
    permissionRevision?: number;
    /** Asks the server for the permissions again. */
    onrecheck?: () => void;
  } = $props();

  // A denied request removes admin access before the identity check completes.
  let adminDenied = $state(false);
  const canAdmin = $derived(permissions.includes("admin") && !adminDenied);
  const canObserve = $derived(permissions.includes("observe:read"));
  let hadAdmin = $state(untrack(() => canAdmin));
  let seenRevision = untrack(() => permissionRevision);

  let status = $state.raw<StorageStatus | null>(null);
  let policy = $state.raw<StorageConfiguration | null>(null);
  let loadError = $state("");
  let controller: AbortController | null = null;

  let limit = $state("");
  let reserve = $state("");
  let limitError = $state("");
  let reserveError = $state("");
  let saving = $state(false);
  let saveError = $state("");
  let saveStatus = $state("");
  let submitted = $state<"limit" | "reserve">("limit");
  let confirming = $state.raw<StoragePolicyUpdate | null>(null);
  /** The key of a save whose result never arrived. The same save reuses it. */
  let unsure = "";
  let expired = false;
  let saveController: AbortController | null = null;
  const mutation = new MutationKey();

  let open = $state(false);
  let page = $state<HTMLElement>();
  let shown = $state.raw<SummaryQueryParams | null>(null);

  const used = $derived(usedBytes(status));
  const notice = $derived(status && pressureNotice(status.pressure.stage));
  const draft = $derived.by(() => {
    const limit_bytes = parseGigabytes(limit, 1);
    const minimum_free_bytes = parseGigabytes(reserve, 0);
    return limit_bytes === null || minimum_free_bytes === null
      ? null
      : { limit_bytes, minimum_free_bytes };
  });
  const changed = $derived(
    draft?.limit_bytes !== policy?.limit_bytes ||
      draft?.minimum_free_bytes !== policy?.minimum_free_bytes,
  );
  const impact = $derived(draft && changed ? limitEffect(status, draft) : null);
  const inside = $derived(
    [
      canAdmin && "Free space",
      canObserve && "details",
      canObserve && "history",
      canAdmin && canObserve && "downloads",
    ].filter((item) => item !== false),
  );

  function fill(from: StorageConfiguration): void {
    limit = toGigabytes(from.limit_bytes);
    reserve = toGigabytes(from.minimum_free_bytes);
  }

  /** Takes the saved limits. What a person has typed stays. */
  function take(next: StorageConfiguration): void {
    const typed =
      policy !== null &&
      (limit !== toGigabytes(policy.limit_bytes) ||
        reserve !== toGigabytes(policy.minimum_free_bytes));
    if (unsure && next.revision !== policy?.revision) forget();
    policy = next;
    if (!typed) fill(next);
  }

  function forget(): void {
    unsure = "";
    saveError = "";
    mutation.reset();
  }

  async function load(): Promise<void> {
    controller?.abort();
    const own = new AbortController();
    controller = own;
    try {
      const next = canObserve ? await storageApi.status(own.signal) : null;
      const saved = next?.policy ?? (await storageApi.policy(own.signal));
      if (own.signal.aborted) return;
      status = next;
      take(saved);
      loadError = "";
    } catch (failure) {
      if (own.signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      loadError = errorMessage(failure);
    }
  }

  function submit(form: typeof submitted): Promise<void> | void {
    if (saving || !policy || !canAdmin) return;
    submitted = form;
    saveError = saveStatus = "";
    limitError =
      parseGigabytes(limit, 1) === null
        ? "Enter a number greater than 0, for example 20."
        : "";
    reserveError =
      parseGigabytes(reserve, 0) === null
        ? "Enter 0 or a greater number, for example 1."
        : "";
    if (!draft) {
      if (reserveError) open = true;
      return tick().then(() => void focusInvalidControl(page));
    }
    if (!changed && !unsure) {
      saveStatus = "Already saved.";
      return;
    }
    const body = { revision: policy.revision, ...draft };
    if (impact?.stage === "stopped" && mutation.forBody(body) !== unsure) {
      confirming = body;
      return;
    }
    return save(body);
  }

  async function save(body: StoragePolicyUpdate): Promise<void> {
    const own = new AbortController();
    saveController = own;
    const typed = [limit, reserve];
    const key = mutation.forBody(body);
    saving = true;
    saveError = "";
    unsure = "";
    try {
      const next = await storageApi.updatePolicy(body, key, own.signal);
      if (own.signal.aborted) return;
      mutation.reset();
      policy = next;
      if (limit === typed[0] && reserve === typed[1]) fill(next);
      saveStatus = "Saved.";
      if (canObserve) void load();
    } catch (failure) {
      if (own.signal.aborted) return;
      expired = isUnauthorized(failure);
      if (expired) onexpired();
      if (isPermissionDenied(failure)) {
        adminDenied = true;
      } else if (isRevisionConflict(failure)) {
        mutation.reset();
        await load();
        if (own.signal.aborted) return;
        saveError =
          "Someone else changed these limits. What you typed is still here. Save again to use it.";
      } else if (mayHaveArrived(failure)) {
        unsure = key;
        saveError =
          "BunnyUI could not confirm that this was saved. Save again to be sure.";
      } else {
        saveError = errorMessage(failure);
      }
    } finally {
      if (saveController === own) saving = false;
    }
  }

  function send(event: SubmitEvent, form: typeof submitted): void {
    event.preventDefault();
    void keepFocus(() => submit(form), [pageHeading]);
  }

  function openDownloads(): void {
    open = true;
    void tick().then(() => {
      const heading = elementById("storage-exports-heading")();
      heading?.focus();
      heading?.scrollIntoView({ block: "start" });
    });
  }

  // A later answer of the server confirms or restores admin access.
  $effect(() => {
    if (permissionRevision === seenRevision) return;
    seenRevision = permissionRevision;
    adminDenied = false;
  });

  $effect(() => {
    if (!canObserve) status = null;
    if (canObserve || canAdmin) untrack(() => void load());
  });

  $effect(() => {
    if (canAdmin) {
      hadAdmin = true;
      return;
    }
    if (!untrack(() => hadAdmin)) return;
    // What the person typed stays for the case that the access comes back.
    saveController?.abort();
    saveController = null;
    saving = false;
    confirming = null;
    saveStatus = "";
    forget();
    void restoreFocusToHeading();
  });

  const stops = [
    onPermissionDenied((_failure, path) => {
      if (/^\/(storage\/policy|exports\/)/.test(path)) adminDenied = true;
    }),
    onRefreshRequested(() => {
      if (expired) saveError = "";
      expired = false;
      void keepFocus(load, [pageHeading]);
    }),
  ];

  onDestroy(() => {
    controller?.abort();
    saveController?.abort();
    for (const stop of stops) stop();
  });
</script>

{#snippet result()}
  <p class="field-error" role="alert">{saveError}</p>
  <p class="action-status" role="status">{saveStatus}</p>
{/snippet}

<!-- Both forms save both limits. -->
<div
  class="page-parts page-column"
  bind:this={page}
  data-together
  data-testid="storage-view"
>
  <h1 id="page-heading" tabindex="-1">Storage</h1>

  {#if loadError}<Notice title="Storage could not be read" tone="error">
      <p role="alert">{loadError}</p>
      <div class="actions">
        <Button onclick={() => void keepFocus(load, [pageHeading])}>
          Try again
        </Button>
      </div>
    </Notice>{/if}

  {#if policy}
    <div class="storage-usage">
      <p data-testid="storage-usage">
        {usageSentence(used, policy.limit_bytes, canObserve)}
      </p>
      {#if used !== null}<progress
          max={policy.limit_bytes}
          value={used}
          aria-label="Storage used"
        ></progress>{/if}
    </div>
    {#if notice}<Notice
        title={notice.title}
        tone={status?.pressure.stage === "stopped" ? "error" : "info"}
      >
        {notice.text}
      </Notice>{/if}
  {:else if !loadError}<p class="action-status" role="status">
      Loading storage…
    </p>{/if}

  {#if canAdmin && policy}
    <form
      class="page-column"
      novalidate
      onsubmit={(event) => send(event, "limit")}
      oninput={() => {
        limitError = "";
        if (submitted === "limit") saveStatus = "";
      }}
    >
      <Field
        id="storage-limit"
        label="Storage limit in GB"
        bind:value={limit}
        error={limitError}
        required
        hint={impact?.text ??
          `BunnyUI deletes single reports after ${DETAIL_DAYS} days and keeps their totals. Near this limit it stores less, and at the limit it stops recording.`}
      />
      {#if submitted === "limit"}{@render result()}{/if}
      <div class="actions">
        <Button type="submit" variant="primary" pending={saving}>Save</Button>
        {#if canObserve}<Button variant="quiet" onclick={openDownloads}>
            Choose a download
          </Button>{/if}
      </div>
    </form>
  {:else if hadAdmin && !canAdmin}
    <AccessDenied
      title="Your account can no longer change storage"
      tone="error"
      {onrecheck}
    >
      Only an administrator can change the limits and download a copy.
    </AccessDenied>
  {:else if !canAdmin}<p class="metadata">
      Only an administrator can change the limits and download a copy.
    </p>{/if}
  {#if !canObserve}<p class="metadata">
      Your account cannot see the used space, the history, or the downloads.
    </p>{/if}

  {#if policy && inside.length}
    <Advanced
      label={new Intl.ListFormat("en-US").format(inside).replace(/^d/, "D")}
      bind:open
    >
      {#if canAdmin}
        <form
          class="page-column"
          novalidate
          onsubmit={(event) => send(event, "reserve")}
          oninput={() => {
            reserveError = "";
            if (submitted === "reserve") saveStatus = "";
          }}
        >
          <Field
            id="storage-reserve"
            label="Always keep free on the disk, in GB"
            bind:value={reserve}
            error={reserveError}
            required
            hint="With less free space than this, BunnyUI stops recording."
          />
          {#if submitted === "reserve"}{@render result()}{/if}
          <div class="actions">
            <Button type="submit" pending={saving}>Save both limits</Button>
          </div>
        </form>
      {/if}
      {#if status}<StorageDetails {status} />{/if}
      {#if canObserve && open}<HistoryStatistics {onexpired} bind:shown />{/if}
      {#if canAdmin && canObserve && open}<StorageExports
          {onexpired}
          ondenied={() => {
            adminDenied = true;
          }}
          {shown}
        />{/if}
    </Advanced>
  {/if}
</div>

<ConfirmDialog
  open={canAdmin && confirming !== null}
  title="Stop recording new reports?"
  description={`${impact?.text ?? ""} Reports from the last ${DETAIL_DAYS} days and all totals stay.`}
  action="Save and stop recording"
  focusFallback={pageHeading}
  focusPending={saving}
  oncancel={() => {
    confirming = null;
  }}
  onconfirm={() => {
    const body = confirming;
    confirming = null;
    if (body) void save(body);
  }}
/>
