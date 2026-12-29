<script lang="ts">
  import { untrack } from "svelte";
  import {
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
  } from "../../shared/api";
  import { elementById, keepFocus } from "../../shared/focus";
  import { dateTime, pluralize } from "../../shared/format";
  import {
    type DecodingJob,
    type MessagePolicy,
    messagesApi,
  } from "../../shared/messages-api";
  import {
    CoalescedRefresh,
    onRefreshRequested,
  } from "../../shared/pending-refresh";
  import { type Channel, sourcesApi } from "../../shared/sources-api";
  import Button from "../../ui/Button.svelte";
  import type { DecodingForm } from "./draft";
  import { jobProgress, jobReason, jobStates } from "./labels";

  let {
    form = $bindable(),
    policies,
    onchanged,
    onexpired,
  }: {
    /** Nothing is read before the section around it is open. */
    form: DecodingForm;
    policies: readonly MessagePolicy[];
    /** A job can add messages to a conversation. */
    onchanged: () => void;
    onexpired: () => void;
  } = $props();

  const id = $props.id();
  const POLL_MS = 2_000;
  const DAY_MS = 86_400_000;
  let channels = $state.raw<Array<Channel & { network: string }> | null>(null);
  let jobs = $state.raw<DecodingJob[]>([]);
  let pending = $state(false);
  let error = $state("");
  let loadError = $state("");
  let unanswered: {
    channelId: string;
    days: number;
    until: Date;
    key: string;
  } | null = null;
  let status = $state("");
  let heading: HTMLElement;
  const running = $derived(jobs.some((job) => job.state === "running"));

  const refresh = new CoalescedRefresh<"all" | "jobs">({
    priorityConflict: "abort",
    backgroundDelay: { kind: "min-interval", intervalMs: POLL_MS },
    execute: async ({ signal, mode }) => {
      try {
        const [listed, found] = await Promise.all([
          messagesApi.jobs(signal),
          mode === "all"
            ? Promise.all(
                policies.map(async (policy) =>
                  (await sourcesApi.channels(policy.network_id, signal)).map(
                    (channel) => ({
                      ...channel,
                      network: policy.network_name,
                    }),
                  ),
                ),
              )
            : null,
        ]);
        if (signal.aborted) return;
        if (found) {
          channels = found.flat().filter((channel) => channel.key_set);
          if (!channels.some((channel) => channel.id === form.channelId))
            form.channelId = channels[0]?.id ?? "";
        }
        const ended = listed.jobs.filter(
          (job) =>
            job.state !== "running" &&
            jobs.some((old) => old.id === job.id && old.state === "running"),
        );
        await keepFocus(() => {
          jobs = listed.jobs;
          loadError = "";
          if (ended.length) {
            for (const job of ended) announce(job);
            onchanged();
          }
        }, [() => heading]);
      } catch (failure) {
        if (signal.aborted) return;
        if (isUnauthorized(failure)) onexpired();
        else loadError = errorMessage(failure);
      }
    },
  });

  function reload(): void {
    if (!pending && document.visibilityState === "visible")
      refresh.requestPriority("all");
    else refresh.reset();
  }

  $effect(() => {
    if (!form.open) return;
    untrack(reload);
    const stop = onRefreshRequested(reload);
    document.addEventListener("visibilitychange", reload);
    return () => {
      document.removeEventListener("visibilitychange", reload);
      stop();
      refresh.reset();
    };
  });
  $effect(() => {
    if (!form.open || !running || pending) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible")
        refresh.requestBackground("jobs");
    }, POLL_MS);
    return () => clearInterval(timer);
  });

  function announce(job: DecodingJob): void {
    status = `Decoding for ${job.channel_name}: ${jobStates[job.state]}.`;
  }

  const buttonId = (job: DecodingJob): string => `${id}-${job.id}`;

  async function change(work: () => Promise<DecodingJob>): Promise<void> {
    if (pending) return;
    refresh.reset();
    pending = true;
    error = status = "";
    try {
      const job = await work();
      if (
        job.state !== "running" &&
        jobs.some((old) => old.id === job.id && old.state === "running")
      )
        onchanged();
      jobs = [job, ...jobs.filter((item) => item.id !== job.id)];
      announce(job);
    } catch (failure) {
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      pending = false;
    }
  }

  function changeJob(
    job: DecodingJob,
    work: (id: string) => Promise<DecodingJob>,
  ): void {
    void keepFocus(
      () => change(() => work(job.id)),
      [elementById(buttonId(job)), () => heading],
    );
  }

  function start(): Promise<void> {
    const { channelId, days } = form;
    return change(async () => {
      const request =
        unanswered?.channelId === channelId && unanswered.days === days
          ? unanswered
          : { channelId, days, until: new Date(), key: crypto.randomUUID() };
      unanswered = null;
      try {
        return await messagesApi.decode(
          request.channelId,
          new Date(request.until.valueOf() - request.days * DAY_MS),
          request.until,
          request.key,
        );
      } catch (failure) {
        if (mayHaveArrived(failure)) unanswered = request;
        throw failure;
      }
    });
  }
</script>

<section class="page-column" aria-labelledby={`${id}-heading`}>
  <h2 id={`${id}-heading`} tabindex="-1" bind:this={heading}>
    Decode older packets
  </h2>
  <p class="field-hint">
    After you added a channel password, BunnyUI can decode packets that it
    stored before. This sends nothing, starts no rule, and changes no stored
    packet. Message text appears only if BunnyUI saves the messages of that
    channel.
  </p>
  {#if channels?.length}
    <form
      data-text="kept"
      onsubmit={(event) => {
        event.preventDefault();
        void keepFocus(start, []);
      }}
    >
      <div class="ui-field">
        <label for={`${id}-channel`}>Channel</label>
        <select
          id={`${id}-channel`}
          disabled={pending}
          onchange={() => (unanswered = null)}
          bind:value={form.channelId}
        >
          {#each channels as channel (channel.id)}<option value={channel.id}>
              {channel.name} ({channel.network})
            </option>{/each}
        </select>
      </div>
      <div class="ui-field">
        <label for={`${id}-days`}>Packets received in</label>
        <select
          id={`${id}-days`}
          disabled={pending}
          onchange={() => (unanswered = null)}
          bind:value={form.days}
        >
          <option value={1}>The last 24 hours</option>
          <option value={7}>The last 7 days</option>
          <option value={30}>The last 30 days</option>
          <option value={90}>The last 90 days</option>
        </select>
      </div>
      <Button type="submit" {pending}>Decode packets</Button>
    </form>
  {:else if channels}
    <p class="metadata">Add a channel password in Connections first.</p>
  {:else if form.open && !loadError}
    <p class="action-status" role="status">Loading channels…</p>
  {/if}
  {#if loadError}
    <p class="field-error" role="alert">{loadError}</p>
    <Button onclick={reload} disabled={pending}>Reload decoding jobs</Button>
  {/if}
  <p class="field-error" role="alert">{error}</p>
  <p class="action-status" role="status">{status}</p>
  {#if jobs.length}
    <ul class="messages-jobs" aria-label="Decoding jobs">
      {#each jobs as job (job.id)}
        <li>
          <strong><bdi>{job.channel_name}</bdi></strong>
          <span>
            {jobStates[job.state]}{job.state === "finished"
              ? ""
              : `, ${jobProgress(job)}% examined`}
          </span>
          {#if job.code}<span class="message-warning">
              {jobReason(job.code)}
            </span>{/if}
          <span class="metadata">
            {job.decoded} of {pluralize(job.examined, "unreadable packet")} decoded,
            {pluralize(job.messages, "message")} added
          </span>
          <span class="metadata">Started {dateTime(job.created_at)}</span>
          {#if job.state === "running"}<Button
              id={buttonId(job)}
              disabled={pending}
              aria-label={`Stop job for ${job.channel_name}, started ${dateTime(job.created_at)}`}
              onclick={() => changeJob(job, messagesApi.stopJob)}
            >
              Stop job
            </Button>{:else if job.state !== "finished" && job.code !== "channel_key_changed"}<Button
              id={buttonId(job)}
              disabled={pending}
              aria-label={`Continue job for ${job.channel_name}, started ${dateTime(job.created_at)}`}
              onclick={() => changeJob(job, messagesApi.continueJob)}
            >
              Continue job
            </Button>{/if}
        </li>
      {/each}
    </ul>
  {/if}
</section>
