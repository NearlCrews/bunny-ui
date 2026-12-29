<script lang="ts">
  import { onMount } from "svelte";
  import { type Command, commandApi } from "../../../shared/command-api";
  import { dateTime } from "../../../shared/format";
  import { liveUnits } from "../../../shared/unit-choice";
  import Button from "../../../ui/Button.svelte";
  import { answerLines } from "./answer-words";
  import { PageRead } from "./page-state.svelte";
  import type { RadioToolProps } from "./tools";

  let { data, node, onexpired }: RadioToolProps = $props();
  const id = $props.id();
  const read = new PageRead(() => onexpired());
  let commands = $state.raw<Command[]>([]);
  let next = $state<string | null>(null);
  let first = $state("");
  let second = $state("");
  const selected = $derived(
    [first, second].map((selection) =>
      commands.find((command) => command.request.id === selection),
    ),
  );
  const radios = $derived(
    new Map(
      data.nodes
        .filter((radio) => radio.network_id === node.network_id)
        .map((radio) => [radio.native_id, radio.name]),
    ),
  );
  const nameOf = (native: string): string => radios.get(native) ?? native;
  const units = $derived(liveUnits());
  const repliedAt = (command: Command): string =>
    command.evidence?.find((item) => item.kind === "reply")?.observed_at ??
    command.changed_at;

  async function load(after?: string): Promise<void> {
    await read.run(async (signal) => {
      const page = await commandApi.page(node.id, after, signal);
      if (signal.aborted) return;
      const known = new Set(
        after ? commands.map((command) => command.request.id) : [],
      );
      const answered = page.commands.filter(
        ({ request, state }) =>
          request.operation === "traceroute" &&
          state === "completed" &&
          !known.has(request.id),
      );
      commands = after ? [...commands, ...answered] : answered;
      next = page.next_after;
      first ||= commands[0]?.request.id ?? "";
      second ||= commands[1]?.request.id ?? "";
    });
  }
  onMount(() => void load());
</script>

{#if read.loading}<p role="status">Loading traceroutes…</p>{/if}
{#if read.error}
  <p class="field-error" role="alert">{read.error}</p>
  <Button onclick={() => void load(next ?? undefined)}>Try again</Button>
{:else if !commands.length && !read.loading}
  <p>No answered traceroutes on this page.</p>
{/if}

{#snippet entries()}
  <option value="">Choose a trace</option>
  {#each commands as command (command.request.id)}
    <option value={command.request.id}>
      {dateTime(repliedAt(command))} from {nameOf(
        command.request.radio.physical_id,
      )}
    </option>
  {/each}
{/snippet}

{#if commands.length}
  <div class="ui-field">
    <label for={`${id}-first`}>First trace</label>
    <select id={`${id}-first`} bind:value={first}>{@render entries()}</select>
  </div>
  <div class="ui-field">
    <label for={`${id}-second`}>Second trace</label>
    <select id={`${id}-second`} bind:value={second}>{@render entries()}</select>
  </div>
  {#if first && first === second}
    <p>Choose two different traces to compare them.</p>
  {:else}
    {#each selected as command, index (index)}
      {#if command}
        {const lines = $derived(answerLines(command, nameOf, units))}
        <section>
          <h2>{index === 0 ? "First trace" : "Second trace"}</h2>
          <p class="metadata">
            {dateTime(repliedAt(command))} from
            <bdi>{nameOf(command.request.radio.physical_id)}</bdi>.
          </p>
          {#each lines as { text, detail }, lineIndex (lineIndex)}
            <p class={{ metadata: detail }}>{text}</p>
          {:else}
            <p>The reply did not include a saved route.</p>
          {/each}
        </section>
      {/if}
    {/each}
  {/if}
{/if}
{#if next && !read.error}
  <Button pending={read.loading} onclick={() => void load(next ?? undefined)}>
    Load older traces
  </Button>
{/if}
