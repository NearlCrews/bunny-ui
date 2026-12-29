<script lang="ts">
  import { onDestroy, onMount, untrack } from "svelte";
  import {
    commandApi,
    type Command,
    type CommandControl,
    type NodeCommandCapabilities,
  } from "../../../shared/command-api";
  import { channelLabel, channelPhrase } from "../../../shared/channel-names";
  import { operations, requested } from "../../../shared/command-labels";
  import { dateTime } from "../../../shared/format";
  import { isPlainClick } from "../../../shared/navigation";
  import { onRefreshRequested } from "../../../shared/pending-refresh";
  import { turnOnSending } from "../../../shared/sending";
  import { liveUnits } from "../../../shared/unit-choice";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import SendingPaused from "../../../ui/SendingPaused.svelte";
  import type { CommandIntent } from "../command-draft";
  import { whenWords } from "../radio-words";
  import {
    preferredRequestChannel,
    rememberRequestChannel,
    requestChannel,
  } from "../request-channel";
  import { viewBlock } from "../review-actions";
  import { PageRead, Review } from "./page-state.svelte";
  import {
    isUnderway,
    isWaiting,
    mergeRequests,
    newestNeighborReply,
    reasonWords,
    requestTitle,
    stateWords,
  } from "./request-words";
  import { answerLines } from "./answer-words";
  import RequestDetails from "./RequestDetails.svelte";
  import ReviewDialog from "./ReviewDialog.svelte";
  import type { RadioToolProps } from "./tools";

  /** A request changes within seconds. Which radio can send changes rarely. */
  const UNDERWAY_MS = 3_000;
  const IDLE_MS = 30_000;

  let {
    mesh,
    data,
    node,
    view,
    onvisit,
    frozen,
    canManage,
    canCommand,
    onexpired,
  }: RadioToolProps = $props();

  const id = $props.id();
  let capabilities = $state.raw<NodeCommandCapabilities | null>(null);
  let control = $state.raw<CommandControl | null>(null);
  let commands = $state.raw<Command[]>([]);
  let next = $state<string | null>(null);
  let loaded = $state(false);
  let status = $state("");
  let fieldError = $state("");
  let advanced = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let left = false;
  const read = new PageRead(() => onexpired());
  const older = new PageRead(() => onexpired());
  const review = new Review<CommandIntent>(
    () => mesh.commandDraft,
    () => onexpired(),
  );

  const senders = $derived(
    capabilities?.sources.filter(
      (item) => item.physical_id !== capabilities?.native_id,
    ) ?? [],
  );
  const ready = $derived(senders.filter((item) => item.ready));
  /** The chosen radio, or the only one that can send. */
  const sender = $derived(
    ready.find((item) => item.id === mesh.commandDraft.source) ??
      (ready.length === 1 && !mesh.commandDraft.source ? ready[0] : undefined),
  );
  const channel = $derived(
    sender ? preferredRequestChannel(sender, mesh.commandDraft.channel) : null,
  );
  const blocked = $derived(
    !canCommand
      ? "Your account cannot send requests."
      : viewBlock(mesh.paused, mesh.outside, "send a request"),
  );
  const fixed = $derived(blocked !== "" || review.current !== null);
  const canPause = $derived(canCommand && canManage);
  const obstacle = $derived.by(() => {
    if (!capabilities) return "";
    if (capabilities.sources.length && !senders.length)
      return "This is your own radio. You can ask the other radios.";
    if (capabilities.reason) return reasonWords(capabilities.reason);
    const [only] = senders;
    if (!ready.length && only && senders.length === 1)
      return `${only.name} cannot send now. ${reasonWords(only.reason)}`;
    if (sender && channel === null)
      return "Your radio has no channel that it can use for this.";
    return ready.length ? "" : "None of your radios can send now.";
  });
  const radioNames = $derived(
    new Map(
      data.nodes
        .filter((item) => item.network_id === node.network_id)
        .reverse()
        .map((item) => [item.native_id, item.name]),
    ),
  );
  const nameOf = (native: string): string => radioNames.get(native) ?? native;
  const intent = $derived(review.current);
  const neighborReply = $derived(newestNeighborReply(commands));
  $effect(() => {
    if (!mesh.paused && neighborReply) {
      const reply = neighborReply;
      untrack(() => mesh.noteRequestedNeighbors(node.id, reply));
    }
  });
  const words = $derived.by(() => {
    if (intent?.kind === "submit")
      return {
        title: "Send this request?",
        action: "Send the request",
        description: intent.description,
      };
    if (intent?.kind === "control")
      return {
        title: "Pause all sending?",
        action: "Pause sending",
        description:
          "Nobody who uses BunnyUI can send until someone turns it on again. What a radio already has still goes out.",
      };
    return {
      title: "Cancel this request?",
      action: "Cancel the request",
      description:
        "BunnyUI does not send it. If your radio already has it, it is too late to stop it.",
    };
  });

  function schedule(): void {
    clearTimeout(timer);
    if (left || mesh.paused || review.saving) return;
    timer = setTimeout(
      () => void reload(true),
      commands.some((item) => isUnderway(item.state)) ? UNDERWAY_MS : IDLE_MS,
    );
  }

  $effect(() => {
    if (mesh.paused || review.saving) clearTimeout(timer);
    else if (loaded && !read.loading) untrack(schedule);
  });

  async function reload(quiet = false): Promise<void> {
    clearTimeout(timer);
    await read.run(async (signal) => {
      const [options, current, page] = await Promise.all([
        commandApi.capabilities(node.id, signal),
        commandApi.control(signal),
        commandApi.page(node.id, undefined, signal),
      ]);
      if (signal.aborted) return;
      capabilities = options;
      control = current;
      const merged = mergeRequests(page.commands, commands);
      commands = merged.commands;
      if (merged.startsOver) next = page.next_after;
      loaded = true;
    }, quiet);
    schedule();
  }

  async function readOlder(): Promise<void> {
    const after = next;
    if (!after) return;
    await older.run(async (signal) => {
      const page = await commandApi.page(node.id, after, signal);
      if (signal.aborted) return;
      const known = new Set(commands.map((item) => item.request.id));
      commands = [
        ...commands,
        ...page.commands.filter((item) => !known.has(item.request.id)),
      ];
      next = page.next_after;
    });
  }

  onMount(() => {
    void reload();
    const stop = onRefreshRequested(() => {
      if (!mesh.paused && !review.saving) void reload(true);
    });
    return stop;
  });
  onDestroy(() => {
    left = true;
    clearTimeout(timer);
  });

  function prepare(): void {
    if (fixed || obstacle || !capabilities) return;
    status = "";
    fieldError = "";
    if (!sender || channel === null) {
      fieldError = "Choose the radio that sends the request.";
      document.getElementById(`${id}-sender`)?.focus();
      return;
    }
    const operation = mesh.commandDraft.operation;
    review.start({
      kind: "submit",
      attempted: false,
      key: crypto.randomUUID(),
      description: `${sender.name} (${sender.physical_id}) asks ${node.name} (${capabilities.native_id}) for ${requested[operation] ?? "an answer"}, on ${channelPhrase(channel.index, sender.channel_names)} and ${capabilities.mqtt_only ? "over MQTT. Your radio also sends it by radio, and that" : `over at most ${sender.hop_limit ?? "an unknown number of"} hops. This`} uses airtime that everybody shares. It waits up to five minutes to be sent. A radio that does not reply may still be working.`,
      channel,
      body: {
        node_id: node.id,
        source_id: sender.id,
        operation,
        epoch: capabilities.epoch,
        channel_index: channel.index,
        ttl_seconds: 300,
        response_timeout_seconds: 60,
      },
    });
  }

  async function confirm(): Promise<void> {
    read.stop();
    const kind = intent?.kind;
    const settled = await review.confirm(async (change, signal) => {
      if (change.kind === "control") {
        control = await commandApi.setControl(change.body, change.key, signal);
        return;
      }
      const result =
        change.kind === "submit"
          ? await commandApi.submit(change.body, change.key, signal)
          : await commandApi.cancel(change.id, change.key, signal);
      if (change.kind === "submit" && result.state !== "rejected")
        rememberRequestChannel(change.channel);
      commands = [
        result,
        ...commands.filter((item) => item.request.id !== result.request.id),
      ];
    });
    if (settled)
      status =
        kind === "submit"
          ? "BunnyUI has your request. Its progress is below."
          : kind === "cancel"
            ? "The request is canceled."
            : "Saved.";
    if (settled !== null) void reload(true);
    else schedule();
  }
</script>

<p class="action-status" role="status">
  {read.loading ? "Loading requests…" : status}
</p>
{#if loaded && neighborReply?.heard.size}
  <a
    class="text-link"
    href={mesh.toolHref("map", "connections")}
    onclick={(event) => {
      if (!isPlainClick(event)) return;
      event.preventDefault();
      if (view === "map") mesh.openTool("connections");
      else onvisit(mesh.toolHref("map", "connections"));
    }}
  >
    Show reported connections on the map
  </a>
{/if}
{#if read.error}
  <p class="field-error" role="alert">{read.error}</p>
  <p><Button onclick={() => void reload()}>Try again</Button></p>
{/if}
{#if capabilities}
  {#if control?.paused}<SendingPaused
      canTurnOn={canPause}
      onchanged={() => void reload(true)}
      onturnon={() => turnOnSending(onexpired)}
    />
  {:else if obstacle}<p>{obstacle}</p>{/if}
  {#if capabilities.identity_review_needed}<p class="metadata">
      This radio shows two different keys, so an answer does not prove who sent
      it. Look at Public key on the page of this radio.
    </p>{/if}
  {#if capabilities.mqtt_only && !capabilities.reason}<p class="metadata">
      This radio reaches you only over MQTT. A request may not reach it.
    </p>{/if}
  {#if canCommand && !capabilities.reason && senders.length}
    <form
      class="page-parts page-column"
      onsubmit={(event) => {
        event.preventDefault();
        prepare();
      }}
    >
      <div class="ui-field">
        <label for={`${id}-operation`}>Ask this radio for</label>
        <select
          id={`${id}-operation`}
          bind:value={mesh.commandDraft.operation}
          disabled={fixed}
        >
          {#each operations as option (option.value)}<option
              value={option.value}
            >
              {requested[option.value] ?? option.label}
            </option>{/each}
        </select>
      </div>
      {#if senders.length > 1}
        <div class="ui-field">
          <label for={`${id}-sender`}>Send it with</label>
          <select
            id={`${id}-sender`}
            bind:value={
              () => sender?.id ?? "",
              (value) => (mesh.commandDraft.source = value)
            }
            disabled={fixed}
            aria-invalid={fieldError ? "true" : undefined}
            aria-describedby={`${id}-error`}
          >
            <option value="">Choose one of your radios</option>
            {#each senders as option (option.id)}
              <option value={option.id} disabled={!option.ready}>
                {option.name}{option.ready ? "" : ", cannot send now"}
              </option>
            {/each}
          </select>
          <p id={`${id}-error`} class="field-error" role="alert">
            {fieldError}
          </p>
        </div>
      {/if}
      {#if sender && sender.channel_indices.length > 1}
        <div class="ui-field">
          <label for={`${id}-channel`}>Channel</label>
          <select
            id={`${id}-channel`}
            bind:value={
              () => String(channel?.index ?? ""),
              (value) => {
                const index = Number(value);
                mesh.commandDraft.channel =
                  value !== "" && sender?.channel_indices.includes(index)
                    ? requestChannel(sender, index)
                    : null;
              }
            }
            disabled={fixed}
          >
            {#each sender.channel_indices as index (index)}<option
                value={String(index)}
              >
                {channelLabel(index, sender.channel_names)}
              </option>{/each}
          </select>
        </div>
      {/if}
      <p class="metadata">
        {sender && senders.length === 1
          ? `${sender.name} sends it. `
          : ""}{capabilities.mqtt_only
          ? "A request goes over MQTT and by radio, and uses airtime that everybody shares."
          : "A request uses airtime that everybody shares."}
      </p>
      <div class="actions">
        <Button
          type="submit"
          variant="primary"
          data-review-trigger="submit"
          disabled={fixed || control?.paused || obstacle !== ""}
        >
          Ask
        </Button>
      </div>
    </form>
  {/if}
  {#if blocked && !capabilities.reason}<p class="metadata">{blocked}</p>{/if}
{/if}
<ReviewDialog
  {review}
  {...words}
  opener={intent?.kind === "cancel"
    ? `cancel-${intent.id}`
    : (intent?.kind ?? "")}
  blocked={blocked ||
    (intent?.kind === "control" && !canManage
      ? "Only an administrator can do this."
      : "")}
  loading={read.loading}
  onconfirm={() => void confirm()}
/>
{#if loaded}
  <section aria-labelledby={`${id}-list`}>
    <h2 id={`${id}-list`}>Earlier requests</h2>
    {#if commands.length}
      <ul class="request-rows">
        {#each commands as command (command.request.id)}
          <li>
            <strong>{requestTitle(command.request.operation)}</strong>
            <span class="metadata" title={dateTime(command.request.created_at)}>
              {whenWords(
                command.request.created_at,
                data.reference_time,
                frozen,
              )}
            </span>
            <span>{stateWords(command)}</span>
            {#each answerLines(command, nameOf, liveUnits()) as line, index (index)}<span
                class={{ metadata: line.detail }}
              >
                {line.text}
              </span>{/each}
            {#if canCommand && isWaiting(command.state)}<Button
                data-review-trigger={`cancel-${command.request.id}`}
                disabled={fixed}
                onclick={() =>
                  review.start({
                    kind: "cancel",
                    attempted: false,
                    id: command.request.id,
                    key: crypto.randomUUID(),
                  })}
              >
                Cancel this request
              </Button>{/if}
          </li>
        {/each}
      </ul>
    {:else}<p class="metadata">No requests yet.</p>{/if}
    {#if next}<Button pending={older.loading} onclick={() => void readOlder()}>
        Show earlier requests
      </Button>{/if}
    <p class="field-error" role="alert">{older.error}</p>
  </section>
  <Advanced
    label={canPause && !control?.paused
      ? "Advanced: pause all sending, and details"
      : "Advanced request details"}
    bind:open={advanced}
  >
    {#if advanced}
      {#if control && !control.paused}
        <p>
          Sending is on for all of BunnyUI: messages, requests, phone apps, and
          rules.
          {#if canPause}
            <Button
              data-review-trigger="control"
              disabled={fixed}
              onclick={() => {
                if (control)
                  review.start({
                    kind: "control",
                    attempted: false,
                    body: { ...control, paused: true },
                    key: crypto.randomUUID(),
                  });
              }}
            >
              Pause all sending
            </Button>
          {/if}
        </p>
      {/if}
      <RequestDetails {senders} {commands} />
      {#if capabilities?.sources_truncated}<p class="metadata">
          BunnyUI lists the first 64 of your radios here.
        </p>{/if}
    {/if}
  </Advanced>
{/if}
