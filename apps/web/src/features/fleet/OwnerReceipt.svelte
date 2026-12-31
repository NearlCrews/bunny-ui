<script lang="ts">
  import { onMount } from "svelte";
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    isPermissionDenied,
    mayHaveArrived,
  } from "../../shared/api";
  import { dateTime } from "../../shared/format";
  import Button from "../../ui/Button.svelte";
  import FactRows from "../../ui/FactRows.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import {
    changes,
    ownerApi,
    pendingOperation,
    reasonText,
    reported,
    SETTINGS,
    settingOf,
    states,
    valueText,
    type OwnerOperation,
    type Submitted,
  } from "./owner";

  let {
    target,
    href,
    ref,
    byKey,
    sent,
    canCancel,
    onsettled,
    onnavigate,
  }: {
    target: string;
    href: (subpath: string) => string;
    ref: string;
    byKey: boolean;
    sent: Submitted | null;
    canCancel: boolean;
    onsettled: (key: string) => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  let operation = $state.raw<OwnerOperation | null>(null);
  let failure = $state("");
  let refused = $state(false);
  let expected: Pick<OwnerOperation, "id" | "action" | "source_id"> | null =
    null;
  let pending = $state(false);
  let checking = $state(false);
  const reading = $derived(operation && reported(operation));
  const words = $derived(
    SETTINGS[settingOf(operation?.action ?? sent?.action ?? "read")],
  );
  const life = new AbortController();
  const cancelKey = crypto.randomUUID();
  let timer: ReturnType<typeof setTimeout> | undefined;
  function show(next: OwnerOperation): void {
    const original = byKey && sent?.key === ref ? sent : null;
    if (
      next.target_id !== target ||
      (!byKey && next.id !== ref) ||
      (expected &&
        (next.id !== expected.id ||
          next.source_id !== expected.source_id ||
          next.action !== expected.action)) ||
      (original &&
        ((original.operationId && next.id !== original.operationId) ||
          next.source_id !== original.source ||
          next.action !== original.action))
    )
      throw new ApiError(
        409,
        "target_mismatch",
        "BunnyUI could not match this receipt to the selected radio.",
      );
    if (original) original.operationId = next.id;
    expected = { id: next.id, source_id: next.source_id, action: next.action };
    operation = next;
    if (byKey && !pendingOperation(next.state)) onsettled(ref);
    if (
      !document.hidden &&
      pendingOperation(next.state) &&
      Date.now() < Date.parse(next.expires_at) + 5_000
    ) {
      clearTimeout(timer);
      timer = setTimeout(() => void check(), 2_000);
    }
  }
  async function check(submission?: Submitted): Promise<void> {
    if (checking || pending || life.signal.aborted) return;
    clearTimeout(timer);
    checking = true;
    failure = "";
    try {
      if (submission?.key === ref && submission.result) {
        const result = await submission.result;
        if (life.signal.aborted) return;
        submission.result = null;
        if ("operation" in result) {
          show(result.operation);
          return;
        }
        if (!mayHaveArrived(result.error)) {
          onsettled(ref);
          refused = true;
          failure = errorMessage(result.error);
          return;
        }
      }
      const next = await ownerApi.operation(
        target,
        ref,
        byKey,
        AbortSignal.any([life.signal, AbortSignal.timeout(10_000)]),
      );
      if (!life.signal.aborted) show(next);
    } catch (error) {
      if (life.signal.aborted) return;
      operation = null;
      failure =
        error instanceof ApiError && error.status === 404
          ? byKey
            ? "No receipt is available for this request. Check again before starting another request."
            : "No saved receipt is available to this account."
          : errorMessage(error);
    } finally {
      if (!life.signal.aborted) checking = false;
    }
  }
  async function cancel(): Promise<void> {
    if (
      !canCancel ||
      checking ||
      pending ||
      failure ||
      operation?.state !== "queued"
    )
      return;
    pending = true;
    clearTimeout(timer);
    try {
      const next = await ownerApi.cancel(
        operation.id,
        cancelKey,
        AbortSignal.any([life.signal, AbortSignal.timeout(10_000)]),
      );
      if (!life.signal.aborted) {
        failure = "";
        show(next);
      }
    } catch (error) {
      if (!life.signal.aborted) {
        pending = false;
        if (!isPermissionDenied(error) && !isUnauthorized(error)) await check();
        if (!life.signal.aborted) failure = errorMessage(error);
      }
    } finally {
      if (!life.signal.aborted) pending = false;
    }
  }
  onMount(() => {
    void check(sent ?? undefined);
    const visible = () => {
      if (document.hidden) clearTimeout(timer);
      else if (operation && pendingOperation(operation.state)) void check();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      life.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  });
</script>

{#if operation}
  <p role="status">
    {operation.code === "owner_readback_mismatch"
      ? reasonText(operation.code)
      : operation.state === "verified" && !reading
        ? "No verified value reported"
        : states[operation.state]}
  </p>
  <FactRows
    facts={[
      {
        name: "Request",
        value: changes(operation.action) ? words.changing : words.reading,
      },
      { name: "Target ID", value: target },
      { name: "Connection ID", value: operation.source_id },
      { name: "Requested at", value: dateTime(operation.created_at) },
      ...(reading
        ? [
            { name: "Radio reported", value: valueText(reading.value) },
            { name: "Read at", value: dateTime(reading.read_at) },
          ]
        : []),
    ]}
  />
  {#if operation.code && operation.code !== "owner_readback_mismatch"}<p>
      {reasonText(operation.code)}
    </p>{/if}
  {#if reading?.blocked && reading.blocked !== operation.code}<p>
      {reasonText(reading.blocked)}
    </p>{/if}
  {#if operation.state === "unknown"}<p>
      The request may have reached the radio. Read this setting to check before
      starting another change.
    </p>{/if}
  {#if operation.state === "queued" && canCancel && !failure}<Button
      {pending}
      disabled={checking}
      onclick={cancel}
    >
      Cancel queued request
    </Button>{/if}
{:else if checking}<p role="status">Checking the saved receipt…</p>{/if}
{#if failure}<p role="alert" class="field-error">{failure}</p>{/if}
{#if refused || (operation && !pendingOperation(operation.state))}
  <LinkButton href={href(words.page)} {onnavigate}>{words.back}</LinkButton>
{/if}
{#if (!refused && failure) || (operation && pendingOperation(operation.state))}
  <Button pending={checking} disabled={pending} onclick={() => void check()}>
    Check request
  </Button>
{/if}
