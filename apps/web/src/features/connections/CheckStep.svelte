<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { ApiError, errorMessage } from "../../shared/api";
  import { restoreFocusToHeading } from "../../shared/focus";
  import { type PollResult, startPolling } from "../../shared/poll";
  import {
    type RadioAddressInput,
    type RadioCheck,
    radioSetupApi,
  } from "../../shared/radio-setup-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import CodeForm from "./CodeForm.svelte";
  import { MeshChoice } from "./mesh-choice.svelte";
  import MeshField from "./MeshField.svelte";
  import ResultStep from "./ResultStep.svelte";
  import { ADD, capitalized, failure, wayOf, WAYS } from "./words";

  const POLL_MS = 1000;

  let {
    id,
    sure,
    radios,
    offerDevices,
    begin,
    onnavigate,
    onvisit,
  }: {
    id: string;
    /** The person already said that this is the radio. */
    sure: boolean;
    radios: number;
    offerDevices: boolean;
    begin: (address: RadioAddressInput) => Promise<void>;
    onnavigate: (event: MouseEvent, href: string) => void;
    onvisit: (path: string) => void;
  } = $props();

  let check = $state.raw<RadioCheck | null>(null);
  /** The check is gone, for example after a day. */
  let gone = $state(false);
  let offline = $state(false);
  let error = $state("");
  let busy = $state(false);
  let name = $state("");
  const mesh = new MeshChoice();
  /** BunnyUI connects the radio without another question. */
  let direct = $state(untrack(() => sure));
  let disposed = false;
  /** Grows with each change by the person, so an older answer cannot undo it. */
  let changes = 0;

  const view = $derived.by(() => {
    if (gone) return "gone";
    if (!check) return "loading";
    if (check.state === "code_needed") return "code";
    if (check.state === "found") return direct ? "waiting" : "found";
    if (check.state === "connected") return "connected";
    if (check.state === "failed" || check.state === "canceled") return "failed";
    return "waiting";
  });
  const words = $derived(check ? WAYS[wayOf(check.address.transport)] : null);

  const problem = $derived(check ? failure(check) : null);

  const title = $derived.by(() => {
    if (view === "gone") return "This attempt has ended";
    if (view === "code") return "Enter the Bluetooth pairing code";
    if (view === "found") return "Is this your radio?";
    if (view === "failed" && problem) return problem.title;
    return "Connecting to your radio";
  });
  // The step changes by itself. Its heading stays the same element and keeps the
  // focus, so a status says the change once in every screen reader.
  const said = $derived(
    view === "loading" || view === "waiting"
      ? ""
      : view === "found"
        ? `${title} ${check?.name ?? ""}`
        : title,
  );

  /** The heading takes the focus of a control that is gone. */
  async function show(next: RadioCheck): Promise<void> {
    if (disposed) return;
    const before = view;
    const known = check?.state === "found";
    check = next;
    if (next.state === "found" && !known) {
      name = next.name ?? "";
      // A radio that returns keeps its mesh, unless the person changes it.
      await mesh.load(next.network_id).catch((failed: unknown) => {
        error = errorMessage(failed);
      });
      // A radio from before, or several mesh groups, still need an answer.
      if (direct && mesh.networks && !mesh.several && !next.network_id)
        void connect().finally(() => (direct = false));
      else direct = false;
    }
    // The form for the code takes the focus itself.
    if (view !== before && view !== "code") await restoreFocusToHeading();
  }

  async function poll(): Promise<PollResult> {
    const seen = changes;
    try {
      const next = await radioSetupApi.check(id);
      if (disposed) return "done";
      offline = false;
      if (seen === changes) await show(next);
    } catch (failed: unknown) {
      if (disposed) return "done";
      gone = failed instanceof ApiError && failed.status === 404;
      offline = !gone;
      if (gone) await restoreFocusToHeading();
    }
    if (offline) return "failed";
    return ["loading", "waiting", "code"].includes(view) ? "again" : "done";
  }

  onMount(() => {
    const stop = startPolling(poll, POLL_MS);
    return () => {
      disposed = true;
      stop();
    };
  });

  async function act(work: () => Promise<void>): Promise<void> {
    if (busy) return;
    busy = true;
    error = "";
    try {
      await work();
    } catch (failed: unknown) {
      if (!disposed) error = errorMessage(failed);
    } finally {
      busy = false;
    }
  }

  const change = (request: Promise<RadioCheck>): Promise<void> => {
    changes += 1;
    return request.then(show);
  };

  const connect = (): Promise<void> =>
    act(async () => {
      if (!mesh.networks) {
        await mesh.load(check?.network_id);
        if (mesh.several) {
          error = "Choose its mesh group, then connect.";
          return;
        }
      }
      await radioSetupApi.connect(id, {
        name: name.trim() || (check?.name ?? ""),
        ...mesh.chosen,
      });
      await change(radioSetupApi.check(id));
    });

  const tryAgain = (): Promise<void> =>
    act(async () => {
      if (!check) return;
      const { transport, endpoint, port, baudrate } = check.address;
      await begin({
        transport,
        endpoint,
        port,
        baudrate,
      } as RadioAddressInput);
    });

  const cancel = (): Promise<void> =>
    act(async () => {
      changes += 1;
      const next = await radioSetupApi.cancel(id);
      if (disposed) return;
      changes += 1;
      if (next.state === "canceled" && next.address.transport === "ble") {
        offline = false;
        await show(next);
      } else chooseOther();
    });

  function chooseOther(): void {
    onvisit(check ? `${ADD}/${wayOf(check.address.transport)}` : ADD);
  }
</script>

{#snippet other(label: string)}
  <Button onclick={chooseOther}>{label}</Button>
{/snippet}

{#if view === "connected" && check?.source_id}
  <ResultStep sourceId={check.source_id} {radios} {offerDevices} {onnavigate} />
{:else}
  <div class="page-column connection-step">
    <h1 id="page-heading" tabindex="-1">{title}</h1>
    {#if view === "gone"}
      <p>Look for the radio again. Nothing was saved.</p>
      <Button variant="primary" onclick={() => onvisit(ADD)}>
        Look for a radio
      </Button>
    {:else if view === "code"}
      <CodeForm
        enter={(code) => change(radioSetupApi.enterCode(id, code))}
        {cancel}
      />
    {:else if view === "found" && check}
      <p><strong><bdi>{check.name}</bdi></strong></p>
      <p>
        {capitalized(words?.on ?? "")}. BunnyUI shows what it hears, and can
        send with it later. Other apps can then use it only through BunnyUI.
      </p>
      <MeshField choice={mesh} />
      <Advanced label="Advanced: name and details">
        <Field
          id="radio-name"
          label="Name in BunnyUI"
          bind:value={name}
          maxlength={120}
        />
        {@render facts(check)}
      </Advanced>
      <div class="actions">
        <Button variant="primary" pending={busy} onclick={() => void connect()}>
          Connect <bdi>{check.name}</bdi>
        </Button>
        {@render other("Choose a different radio")}
      </div>
    {:else if view === "failed" && check && problem}
      <p>{problem.text}</p>
      <div class="actions">
        {#if check.code === "radio_already_connected"}
          <a
            class="ui-button button-primary"
            href="/map"
            onclick={(event) => onnavigate(event, "/map")}
          >
            See my mesh
          </a>
        {:else}
          <Button
            variant="primary"
            pending={busy}
            onclick={() => void tryAgain()}
          >
            Try again
          </Button>
        {/if}
        {@render other("Choose a different radio")}
      </div>
      <Advanced label="Advanced: what BunnyUI tried">
        {@render facts(check)}
      </Advanced>
    {:else}
      <p role="status">
        {check?.address.transport === "ble"
          ? "Bluetooth can take a few minutes the first time."
          : "This usually takes a few seconds."}
      </p>
      <Button pending={busy} disabled={!check} onclick={() => void cancel()}>
        Cancel
      </Button>
    {/if}
    {#if offline}
      <p role="status">BunnyUI is not responding. This page keeps trying.</p>
    {/if}
    <p class="field-error" role="alert">{error}</p>
    <p class="sr-only" role="status">{said}</p>
  </div>
{/if}

{#snippet facts(value: RadioCheck)}
  <dl class="step-facts">
    {#if value.node_id}<dt>Radio ID</dt>
      <dd>{value.node_id}</dd>{/if}
    {#if value.firmware}<dt>Firmware</dt>
      <dd>{value.firmware}</dd>{/if}
    <dt>{words?.address}</dt>
    <dd>
      <bdi>
        {value.address.endpoint}{#if value.address.transport === "tcp"}:{value
            .address.port}{/if}
      </bdi>
    </dd>
    {#if value.address.transport === "serial"}<dt>Speed</dt>
      <dd>{value.address.baudrate}</dd>{/if}
    {#if value.code}<dt>Result</dt>
      <dd>{value.code.replaceAll("_", " ")}</dd>{/if}
  </dl>
{/snippet}
