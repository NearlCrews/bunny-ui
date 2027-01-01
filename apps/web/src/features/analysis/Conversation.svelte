<script lang="ts">
  import { onMount, type Snippet, tick, untrack } from "svelte";
  import {
    type AvailabilityView,
    analysisApi,
    type PreviewView,
    type RunView,
    type Subject,
    type ThreadView,
  } from "../../shared/analysis-api";
  import type {
    AnalysisSession,
    WorkspaceSource,
    WorkspaceView,
  } from "../../shared/analysis-session";
  import {
    ApiError,
    errorMessage,
    isPermissionDenied,
    isUnauthorized,
  } from "../../shared/api";
  import { elementById, keepFocus, restoreLostFocus } from "../../shared/focus";
  import { dateTime } from "../../shared/format";
  import { onRefreshRequested } from "../../shared/pending-refresh";
  import { characterCount, limitField } from "../../shared/text-limit";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import TextCount from "../../ui/TextCount.svelte";
  import PreviewData from "./PreviewData.svelte";
  import RunItem from "./RunItem.svelte";
  import ScopeBar from "./ScopeBar.svelte";
  import {
    aliasNames,
    blockedText,
    isActive,
    money,
    SCRIPTED,
    stageText,
  } from "./labels";
  import {
    emptyView,
    PERIOD_ID,
    questionOf,
    scopeOf,
    type Suggestion,
    subjectOf,
    suggestions,
    viewKey,
    viewOfRun,
  } from "./scope";

  const POLL = 1500;
  const MAX_QUESTION = 1000;
  const NO_PROVIDER = "provider_not_configured";

  let {
    session = $bindable(),
    view = null,
    look = null,
    earlier,
    more,
    permissions,
    onthread,
    onchanged,
    onnavigate,
    onreveal,
    onrule,
    onexpired,
  }: {
    session: AnalysisSession;
    view?: WorkspaceView | null;
    look?: WorkspaceSource["look"];
    /** The earlier questions, below a new question. */
    earlier: Snippet;
    /** The last part of `Advanced`. */
    more: Snippet;
    permissions: readonly string[];
    /** Runs after a question started a new thread, or the thread is gone. */
    onthread?: (id: string | null) => void;
    /** Runs after a question started or ended. */
    onchanged?: () => void;
    onnavigate: (event: MouseEvent, path: string) => void;
    onreveal?: (subject: Subject) => string;
    onrule?: (template: string, nodeId: string | null) => void;
    onexpired: () => void;
  } = $props();

  const isAdmin = $derived(permissions.includes("admin"));
  const draftRule = $derived(
    permissions.includes("rules:manage") ? onrule : undefined,
  );
  const uid = $props.id();
  const textId = `${uid}-question`;
  let availability = $state.raw<AvailabilityView | null>(null);
  let thread = $state.raw<ThreadView | null>(null);
  let availabilityError = $state("");
  let threadError = $state("");
  let error = $state("");
  let working = $state<"preview" | "send" | "">("");
  let shown = $state(false);
  let advanced = $state(false);
  /** A follow-up keeps the facts of the last answer until the person asks for newer ones. */
  let renewed = $state(false);
  let announced = $state("");
  let disposed = false;

  const runs = $derived(thread?.runs ?? []);
  const last = $derived(runs.at(-1));
  const running = $derived(last !== undefined && isActive(last));
  /** A new state of the same run must not restart the reads. */
  const runningId = $derived(running ? last?.id : undefined);
  const names = $derived(aliasNames(thread?.aliases ?? []));
  const keep = $derived(last !== undefined && !renewed);
  /** The map moves on by itself, so only an explicit choice takes its view. */
  const scope = $derived(session.scope ?? scopeOf(emptyView()));
  const blocked = $derived(availability?.blocked ?? null);
  const scripted = $derived(availability?.fixture_mode ?? false);
  const loadError = $derived(threadError || availabilityError);
  const own = $derived<Suggestion>({ text: session.text, scope });
  /** What the person chose. The clock is not part of it, so a repeated send stays the same. */
  const signature = (question: Suggestion): string =>
    JSON.stringify([question.text, session.threadId, question.scope, keep]);
  const current = $derived(
    session.prepared?.key === signature(own) ? session.prepared.preview : null,
  );
  /** Without a provider, the field shows only what was typed before. */
  const writable = $derived(
    blocked !== NO_PROVIDER || last !== undefined || session.text !== "",
  );
  const limited = $derived(viewKey(scope.view) !== viewKey(emptyView()));

  function failed(failure: unknown): string {
    if (isUnauthorized(failure)) {
      onexpired();
      return "";
    }
    return errorMessage(failure);
  }

  let availabilityReads = 0;
  async function loadAvailability(signal?: AbortSignal): Promise<void> {
    const read = ++availabilityReads;
    try {
      const next = await analysisApi.availability(signal);
      if (disposed || read !== availabilityReads) return;
      availability = next;
      availabilityError = "";
    } catch (failure) {
      if (
        disposed ||
        signal?.aborted ||
        read !== availabilityReads ||
        isPermissionDenied(failure)
      )
        return;
      availabilityError = failed(failure);
    }
  }

  /** Return whether the thread was read. */
  async function loadThread(
    id: string,
    signal?: AbortSignal,
  ): Promise<boolean> {
    const stale = (): boolean =>
      disposed || Boolean(signal?.aborted) || session.threadId !== id;
    try {
      const next = await analysisApi.thread(id, signal);
      if (stale()) return false;
      thread = next;
      threadError = "";
      return true;
    } catch (failure) {
      if (stale()) return false;
      if (failure instanceof ApiError && failure.status === 404) {
        thread = null;
        session.threadId = null;
        onthread?.(null);
        threadError =
          "This question thread does not exist. It may have been deleted.";
      } else threadError = failed(failure);
      return false;
    }
  }

  async function reload(): Promise<void> {
    threadError = "";
    await Promise.all([
      loadAvailability(),
      session.threadId && loadThread(session.threadId),
    ]);
  }

  /** Read what the end of a run changed: its names, the spending, and the list. */
  async function settle(next: RunView): Promise<void> {
    await Promise.all([
      loadThread(next.thread_id).then((read) => read || accept(next)),
      loadAvailability(),
    ]);
    if (!disposed) onchanged?.();
  }

  onMount(() => {
    const controller = new AbortController();
    void loadAvailability(controller.signal);
    // A read that failed because the session expired runs again after sign-in.
    const stop = onRefreshRequested(() => {
      void loadAvailability(controller.signal);
      if (session.threadId)
        void loadThread(session.threadId, controller.signal);
    });
    return () => {
      disposed = true;
      stop();
      controller.abort();
    };
  });

  $effect(() => {
    const id = session.threadId;
    const controller = new AbortController();
    untrack(() => {
      if (thread?.id !== id) thread = null;
      renewed = false;
      error = "";
      if (id) void loadThread(id, controller.signal);
    });
    return () => controller.abort();
  });

  // The state of a run is durable, so a closed page misses nothing.
  $effect(() => {
    const id = runningId;
    if (!id) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async (): Promise<void> => {
      try {
        const next = await analysisApi.run(id, controller.signal);
        if (controller.signal.aborted) return;
        if (!isActive(next)) {
          announced = stageText(next);
          await settle(next);
          return;
        }
        threadError = "";
        accept(next);
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (isUnauthorized(failure)) {
          onexpired();
          return;
        }
        if (failure instanceof ApiError && failure.status === 404) {
          if (session.threadId) await loadThread(session.threadId);
          onchanged?.();
          return;
        }
        threadError = errorMessage(failure);
      }
      timer = setTimeout(() => void poll(), POLL);
    };
    timer = setTimeout(() => void poll(), POLL);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });

  function accept(next: RunView): void {
    if (!thread || thread.id !== next.thread_id) return;
    const text = stageText(next);
    if (text !== announced) announced = text;
    thread = {
      ...thread,
      runs: thread.runs.some((run) => run.id === next.id)
        ? thread.runs.map((run) => (run.id === next.id ? next : run))
        : [...thread.runs, next],
    };
  }

  function problem(question: Suggestion): string {
    const text = question.text.trim();
    if (!text) return "Enter a question.";
    if (characterCount(text) > MAX_QUESTION)
      return `Shorten the question to ${MAX_QUESTION.toLocaleString()} characters.`;
    return "";
  }

  async function prepare(
    asked: AnalysisSession,
    question: Suggestion,
  ): Promise<PreviewView | null> {
    // The person can open another thread during the requests, so nothing is read after them.
    const [key, kept] = [signature(question), keep];
    if (session.prepared?.key === key) return session.prepared.preview;
    // The page can be open for hours, so the period counts back from a new time.
    availability = await analysisApi.availability();
    const preview = await analysisApi.preview(
      questionOf(asked, question.scope, availability.now, kept),
    );
    if (disposed) return null;
    session.prepared = { key, preview };
    return preview;
  }

  /** A suggested question leaves the text in the field alone. */
  async function run(
    kind: "preview" | "send",
    question: Suggestion = own,
  ): Promise<void> {
    if (working || running) return;
    error = problem(question);
    if (error) {
      document.getElementById(textId)?.focus();
      return;
    }
    working = kind;
    const chosen = session.scope;
    const asked = { ...session, text: question.text };
    const same = (): boolean =>
      session.threadId === asked.threadId && session.scope === chosen;
    try {
      const preview = await prepare(asked, question);
      if (!preview) return;
      if (preview.blocked) error = blockedText(preview.blocked);
      if (kind === "preview") {
        shown = advanced = true;
        await tick();
        document.getElementById("analysis-preview")?.focus();
        return;
      }
      if (preview.blocked) return;
      const started = await analysisApi.start(preview.run_id);
      // The session outlives this view, and the question is on its way in any case.
      session.prepared = null;
      if (session.text === asked.text) session.text = "";
      const stays = same();
      if (stays) session.threadId = started.thread_id;
      if (disposed) return;
      if (stays) {
        shown = renewed = false;
        announced = stageText(started);
        if (asked.threadId) accept(started);
        else onthread?.(started.thread_id);
        // The button that sent it is disabled until the answer is there.
        restoreLostFocus([elementById(textId)]);
      }
      onchanged?.();
    } catch (failure) {
      // The service refused this preview. After another failure, it may have started.
      if (failure instanceof ApiError && failure.status < 500)
        session.prepared = null;
      if (disposed) return;
      const text = failed(failure);
      if (same()) error = text;
    } finally {
      working = "";
    }
  }

  async function cancel(target: RunView): Promise<void> {
    try {
      const next = await analysisApi.cancel(target.id);
      announced = stageText(next);
      await settle(next);
      if (!disposed) document.getElementById(textId)?.focus();
    } catch (failure) {
      threadError = failed(failure);
    }
  }

  function renew(): void {
    if (last) session.scope = viewOfRun(last.scope, names);
    renewed = true;
  }
</script>

<div class="conversation page-parts">
  <p class="field-error" role="alert">{loadError}</p>
  {#if loadError && (session.threadId || !availability)}<Button
      onclick={() => void keepFocus(reload, [elementById(textId)])}
    >
      Reload
    </Button>{/if}
  {#if session.threadId && !thread && !loadError}<p
      class="action-status"
      role="status"
    >
      Loading the question…
    </p>{/if}
  {#each runs as item (item.id)}
    <RunItem
      run={item}
      {names}
      {scripted}
      oncancel={cancel}
      {onreveal}
      onrule={draftRule}
    />
  {/each}
  <p class="sr-only" role="status">{announced}</p>

  {#if !session.threadId}
    {#if availability && blocked !== NO_PROVIDER}<p class="lede">
        {scripted
          ? SCRIPTED
          : `Your question and calculated facts go to ${availability.provider}, with stand-ins such as Node-1 for the names of radios. Each question costs money, at most ${money(availability.run_limit)}.`}
      </p>{/if}
    {#if limited}<p class="metadata">
        About <bdi>{subjectOf(scope.view)}</bdi>
      </p>{/if}
  {/if}
  {#if blocked}
    <Notice
      title={blocked === NO_PROVIDER
        ? "Set up AI to ask questions"
        : "Questions cannot be sent now"}
    >
      <p>{blockedText(blocked)}</p>
      {#if isAdmin && blocked !== "analysis_storage_limited"}<a
          class="ui-button"
          href="/settings/analysis"
          onclick={(event) => onnavigate(event, "/settings/analysis")}
        >
          {blocked === NO_PROVIDER ? "Set up AI" : "AI settings"}
        </a>{/if}
    </Notice>
  {:else if availability && !session.threadId}
    <ul class="link-rows" aria-label="Suggested questions">
      {#each suggestions(scope, look) as item (item.text)}<li>
          <button
            type="button"
            class="link-row"
            disabled={Boolean(working)}
            onclick={() =>
              void keepFocus(() => run("send", item), [elementById(textId)])}
          >
            <strong>{item.text}</strong>
          </button>
        </li>{/each}
    </ul>
  {/if}

  <form
    data-text="kept"
    class="question-form"
    aria-label="Question"
    novalidate
    onsubmit={(event) => {
      event.preventDefault();
      void keepFocus(() => run("send"), [elementById(textId)]);
    }}
  >
    {#if writable}
      <div class="ui-field">
        <label for={textId}>
          {last ? "Ask something else" : "Or ask your own question"}
        </label>
        <textarea
          id={textId}
          name="question"
          rows="3"
          readonly={Boolean(working)}
          aria-invalid={error ? "true" : undefined}
          aria-describedby={`${textId}-size ${textId}-error`}
          value={session.text}
          oninput={(event) => {
            session.text = limitField(
              event.currentTarget,
              session.text,
              MAX_QUESTION,
              characterCount,
            );
            error = "";
          }}
          onkeydown={(event) => {
            if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey))
              return;
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }}></textarea>
        <TextCount
          id={`${textId}-size`}
          text={session.text}
          limit={MAX_QUESTION}
          measure={characterCount}
        />
        <p id={`${textId}-error`} class="field-error" role="alert">{error}</p>
      </div>
    {/if}
    <Advanced label="Advanced: what Ask reads and sends" bind:open={advanced}>
      {#if keep && last}
        <p>
          The next question uses the same records, up to {dateTime(
            last.scope.cutoff,
          )}.
        </p>
        <Button
          disabled={Boolean(working) || running}
          onclick={() => void keepFocus(renew, [elementById(PERIOD_ID)])}
        >
          Use newer records
        </Button>
      {:else}
        <ScopeBar
          bind:scope={() => scope, (next) => (session.scope = next)}
          {view}
          disabled={Boolean(working)}
        />
      {/if}
      <p>
        BunnyUI adds no messages, exact positions, or keys. The preview shows
        the first request, with what you typed. The AI can then ask for more
        calculated facts.{last
          ? " Up to three earlier questions and answers go with the next one."
          : ""}
      </p>
      <Button
        pending={working === "preview"}
        disabled={!availability || !writable || running || Boolean(working)}
        onclick={() =>
          void keepFocus(() => run("preview"), [elementById(textId)])}
      >
        {working === "preview" ? "Preparing…" : "Show what would be sent"}
      </Button>
      {#if shown && current}<PreviewData preview={current} {scripted} />{/if}
      {#if availability && !scripted}<p class="metadata">
          {availability.model_name} through {availability.provider}. At most {money(
            availability.run_limit,
          )} a question.
          {money(availability.spent.day ?? 0)} of {money(
            availability.day_limit,
          )} used today.
        </p>{/if}
    </Advanced>
    {#if writable}<div class="actions">
        <Button
          type="submit"
          variant="primary"
          pending={working === "send"}
          disabled={!availability ||
            Boolean(blocked) ||
            running ||
            Boolean(working)}
        >
          {working === "send" ? "Asking…" : "Ask"}
        </Button>
      </div>{/if}
  </form>
  {#if !session.threadId}{@render earlier()}{/if}
  {@render more()}
</div>
