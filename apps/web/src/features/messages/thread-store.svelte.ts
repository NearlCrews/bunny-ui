import { tick } from "svelte";
import {
  ApiError,
  errorMessage,
  isPermissionDenied,
  isUnauthorized,
  mayHaveArrived,
} from "../../shared/api";
import { keepFocus } from "../../shared/focus";
import {
  type Conversation,
  type Message,
  type MessagePage,
  type MessagePageOptions,
  type MessageReaction,
  type MessageSenders,
  messagesApi,
} from "../../shared/messages-api";
import {
  CoalescedRefresh,
  LIVE_BACKGROUND_DELAY,
  onRefreshRequested,
} from "../../shared/pending-refresh";
import { newAttempt, type SendAttempt } from "./draft";
import {
  covers,
  fromPages,
  indexById,
  isNew,
  lastSequence,
  reaches,
  type ThreadState,
  withEarlier,
  withMessage,
  withNewer,
  withoutText,
  withRead,
} from "./thread";
import type { ThreadStore } from "./thread-store-types";

/** A reader this close to the end follows new messages. */
export const END_DISTANCE = 96;
/** After a key, the wheel, or a finger moved the list, nothing pulls it back this long. */
const MOVING_MS = 500;
const HIGHLIGHT_MS = 1600;
const MAX_REFRESH_PAGES = 10;
/** The largest page that the service gives. */
const WINDOW_LIMIT = 100;

export interface CreateThreadStoreOptions {
  conversationId: string;
  canSend: () => boolean;
  reactions: () => Record<string, SendAttempt>;
  onchanged: (conversation: Conversation) => void;
  ondeleted: () => void;
  onexpired: () => void;
}

const reactionKey = (messageId: string, emoji: string): string =>
  JSON.stringify([messageId, emoji]);

function withEntry<T>(
  map: Record<string, T>,
  key: string,
  value: T | undefined,
): Record<string, T> {
  const { [key]: _removed, ...rest } = map;
  return value === undefined ? rest : { ...rest, [key]: value };
}

export interface ManagedThreadStore extends ThreadStore {
  refreshSenders(priority?: boolean): void;
}

export function createThreadStore(
  options: CreateThreadStoreOptions,
): ManagedThreadStore {
  const own = options.conversationId;
  let conversation = $state.raw<Conversation | null>(null);
  let state = $state.raw<ThreadState | null>(null);
  let senders = $state.raw<MessageSenders | null>(null);
  let missing = $state(false);
  let error = $state("");
  let status = $state("");
  let earlier = $state(false);
  let newer = $state(false);
  let readBefore = $state<number | null>(null);
  let atEnd = $state(true);
  let endVisible = $state(false);
  let reactionPending = $state.raw<Record<string, true>>({});
  let cancelPending = $state.raw<Record<string, true>>({});
  let reactionErrors = $state.raw<Record<string, string>>({});
  let highlightedId = $state<string | null>(null);

  let replacing = false;
  let depth = 1;
  let reading = 0;
  let movedAt = -MOVING_MS;
  let disposed = false;
  let region: HTMLDivElement | undefined;
  let endMarker: HTMLSpanElement | undefined;
  let endObserver: IntersectionObserver | null = null;
  let highlightTimer: ReturnType<typeof setTimeout> | undefined;

  const shown = $derived(state?.messages ?? []);
  const firstNew = $derived(
    readBefore === null
      ? undefined
      : shown.find((message) => isNew(message, readBefore ?? 0))?.id,
  );
  const waiting = $derived(
    atEnd
      ? 0
      : shown.filter((message) =>
          isNew(message, conversation?.read_sequence ?? 0),
        ).length,
  );
  const byId = $derived(indexById(shown));

  function fail(failure: unknown): string {
    if (isUnauthorized(failure)) options.onexpired();
    return isUnauthorized(failure) || isPermissionDenied(failure)
      ? ""
      : errorMessage(failure);
  }

  /** The end of the list is the end of the conversation only when nothing newer is left to load. */
  function setAtEnd(value: boolean): void {
    atEnd = value && !state?.after;
  }

  function scrolled(): void {
    if (region)
      setAtEnd(
        region.scrollHeight - region.scrollTop - region.clientHeight <
          END_DISTANCE,
      );
  }

  function stay(): void {
    if (!region) return;
    if (performance.now() - movedAt < MOVING_MS) scrolled();
    else region.scrollTop = region.scrollHeight;
  }

  /** Show another part of the conversation. Messages between two parts are never missing. */
  async function replaceWith(part?: MessagePageOptions): Promise<boolean> {
    if (replacing) return false;
    replacing = true;
    try {
      const page = await messagesApi.page(own, part);
      if (disposed) return false;
      state = fromPages(page.messages, page.next_before, null, page.next_after);
      conversation = withRead(
        page.conversation,
        conversation?.read_sequence ?? 0,
        state.messages,
      );
      depth = 1;
      error = "";
      options.onchanged(conversation);
      return true;
    } catch (failure) {
      if (!disposed) error = fail(failure);
      return false;
    } finally {
      replacing = false;
    }
  }

  async function follow(): Promise<void> {
    if (state?.after && !(await replaceWith())) return;
    await tick();
    atEnd = true;
    depth = 1;
    if (region) region.scrollTop = region.scrollHeight;
  }

  interface ReadAgain {
    conversation: Conversation;
    state: ThreadState;
  }

  async function readEnd(signal: AbortSignal): Promise<ReadAgain> {
    let page = await messagesApi.page(own, null, signal);
    const newest = page.conversation;
    const messages = [...page.messages];
    for (
      let pages = 1;
      page.next_before &&
      pages < MAX_REFRESH_PAGES &&
      (atEnd ? pages < depth : !reaches(messages, state));
      pages += 1
    ) {
      page = await messagesApi.page(own, page.next_before, signal);
      messages.push(...page.messages);
    }
    return {
      conversation: newest,
      state: fromPages(messages, page.next_before, atEnd ? null : state),
    };
  }

  /** Read the messages on the screen again while newer ones are not loaded. */
  async function readWindow(
    window: ThreadState,
    signal: AbortSignal,
  ): Promise<ReadAgain> {
    const middle = window.messages[window.messages.length >> 1]?.id;
    const first = await messagesApi.page(
      own,
      { around: middle, limit: WINDOW_LIMIT },
      signal,
    );
    const messages = [...first.messages];
    let before = first.next_before;
    let after = first.next_after;
    for (
      let pages = 1;
      before && pages < MAX_REFRESH_PAGES && !reaches(messages, window);
      pages += 1
    ) {
      const page = await messagesApi.page(own, before, signal);
      messages.push(...page.messages);
      before = page.next_before;
    }
    for (
      let pages = 1;
      after && pages < MAX_REFRESH_PAGES && !covers(messages, window);
      pages += 1
    ) {
      const page = await messagesApi.page(own, { after }, signal);
      messages.unshift(...page.messages);
      after = page.next_after;
    }
    return {
      conversation: first.conversation,
      state: fromPages(messages, before, window, after),
    };
  }

  const sendersRefresh = new CoalescedRefresh<"senders">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      if (!options.canSend()) {
        senders = null;
        return;
      }
      try {
        const radios = await messagesApi.senders(own, signal);
        if (!signal.aborted) senders = radios;
      } catch (failure) {
        if (signal.aborted) return;
        if (isPermissionDenied(failure)) senders = null;
        else error = fail(failure);
      }
    },
  });

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      const before = state;
      try {
        const read = await (before?.after
          ? readWindow(before, signal)
          : readEnd(signal));
        if (signal.aborted) return;
        if (state !== before && (state?.after || before?.after)) {
          // The reader went to another part meanwhile, so this answer is for the wrong one.
          reload();
          return;
        }
        const { conversation: newest, state: next } = read;
        const first = state === null;
        if (first && newest.unread) readBefore = newest.read_sequence;
        const known = withRead(
          newest,
          conversation?.read_sequence ?? 0,
          next.messages,
        );
        const arrived =
          lastSequence(next.messages) !== lastSequence(state?.messages ?? []);
        const height = region?.scrollHeight;
        await keepFocus(() => {
          state = next;
          conversation = known;
          missing = false;
          error = "";
        }, [() => region]);
        options.onchanged(known);
        await tick();
        if (first) await follow();
        else if (atEnd && (arrived || region?.scrollHeight !== height)) stay();
      } catch (failure) {
        if (signal.aborted) return;
        if (
          failure instanceof ApiError &&
          failure.code === "message_not_found"
        ) {
          // The message in the middle expired. The newest part always exists.
          if (state === before) void follow();
        } else if (failure instanceof ApiError && failure.status === 404) {
          missing = true;
          state = null;
        } else error = fail(failure);
      }
    },
  });

  const stopRefreshRequests = onRefreshRequested(() => reload());

  function reload(deleted = false): void {
    if (deleted && state) state = fromPages([], null);
    refresh.requestPriority("all");
    refreshSenders(true);
  }

  function refreshBackground(): void {
    if (state) refresh.requestBackground("all");
  }

  function refreshSenders(priority = false): void {
    if (!options.canSend()) {
      sendersRefresh.reset();
      senders = null;
      return;
    }
    if (priority) sendersRefresh.requestPriority("senders");
    else sendersRefresh.requestBackground("senders");
  }

  function markRead(force = false): void {
    if (!conversation || !state) return;
    if (
      !force &&
      (!atEnd ||
        !endVisible ||
        !endMarker?.getClientRects().length ||
        endMarker.closest("[inert]") ||
        document.visibilityState !== "visible")
    )
      return;
    const sequence = lastSequence(state.messages);
    if (sequence <= Math.max(conversation.read_sequence, reading)) return;
    reading = sequence;
    void messagesApi.read(own, sequence).then(
      (position) => {
        if (disposed || !conversation) return;
        conversation = withRead(
          conversation,
          position.sequence,
          state?.messages ?? [],
        );
        options.onchanged(conversation);
      },
      () => {
        if (reading === sequence) reading = 0;
      },
    );
  }

  async function loadEarlier(): Promise<void> {
    if (earlier || !state?.before) return;
    earlier = true;
    try {
      let shown: ThreadState | null;
      let page: MessagePage;
      do {
        shown = state;
        if (!shown?.before) return;
        page = await messagesApi.page(own, shown.before);
        if (disposed) return;
      } while (state !== shown);
      const height = region?.scrollHeight ?? 0;
      const top = region?.scrollTop ?? 0;
      state = withEarlier(shown, page);
      depth += 1;
      error = "";
      await tick();
      if (region) region.scrollTop = top + region.scrollHeight - height;
    } catch (failure) {
      if (!disposed) error = fail(failure);
    } finally {
      earlier = false;
    }
  }

  async function loadNewer(): Promise<void> {
    if (newer || !state?.after) return;
    newer = true;
    try {
      let shown: ThreadState | null;
      let page: MessagePage;
      do {
        shown = state;
        if (!shown?.after) return;
        page = await messagesApi.page(own, { after: shown.after });
        if (disposed) return;
      } while (state !== shown);
      state = withNewer(shown, page);
      error = "";
      await tick();
      scrolled();
    } catch (failure) {
      if (!disposed) error = fail(failure);
    } finally {
      newer = false;
    }
  }

  async function loadAround(messageId: string): Promise<boolean> {
    if (byId.has(messageId)) return true;
    if (!(await replaceWith({ around: messageId }))) return false;
    atEnd = false;
    return byId.has(messageId);
  }

  function sent(message: Message): void {
    if (disposed || !state) return;
    // A message cannot join a part that does not reach the end, so follow() loads the end.
    if (message.tapback || !state.after) state = withMessage(state, message);
    if (message.tapback) refresh.requestPriority("all");
    else void follow().then(() => refresh.requestPriority("all"));
  }

  async function send(
    text: string,
    replyTo: string | null,
    tapback: boolean,
    attempt: SendAttempt,
  ): Promise<void> {
    sent(
      await messagesApi.send(
        own,
        {
          source_id: attempt.sourceId,
          text,
          reply_to: replyTo,
          tapback,
          epoch: attempt.epoch,
        },
        attempt.key,
      ),
    );
  }

  async function react(
    message: Message,
    emoji: string,
    sourceId: string,
  ): Promise<boolean> {
    const pendingKey = reactionKey(message.id, emoji);
    if (reactionPending[pendingKey] || !senders) return false;
    reactionPending = withEntry(reactionPending, pendingKey, true);
    reactionErrors = withEntry(reactionErrors, message.id, undefined);
    status = "";
    const reactionsMap = options.reactions();
    const action = JSON.stringify([own, message.id, sourceId, emoji]);
    const attempt = reactionsMap[action] ?? newAttempt(sourceId, senders.epoch);
    reactionsMap[action] = attempt;
    try {
      await send(emoji, message.id, true, attempt);
      if (reactionsMap[action]?.key === attempt.key)
        delete reactionsMap[action];
      status = `Reaction ${emoji} queued.`;
      return true;
    } catch (failure) {
      if (!mayHaveArrived(failure) && reactionsMap[action]?.key === attempt.key)
        delete reactionsMap[action];
      const text = fail(failure);
      if (text) reactionErrors = withEntry(reactionErrors, message.id, text);
      return false;
    } finally {
      reactionPending = withEntry(reactionPending, pendingKey, undefined);
    }
  }

  async function cancel(commandId: string): Promise<boolean> {
    if (cancelPending[commandId]) return false;
    cancelPending = withEntry(cancelPending, commandId, true);
    status = "";
    let ok = false;
    try {
      await messagesApi.cancel(commandId, crypto.randomUUID());
      status = "Message canceled.";
      ok = true;
    } catch (failure) {
      status = fail(failure);
    } finally {
      cancelPending = withEntry(cancelPending, commandId, undefined);
    }
    refresh.requestPriority("all");
    return ok;
  }

  async function deleteMessage(
    target: MessageReaction,
    key: string,
  ): Promise<boolean> {
    await messagesApi.deleteMessage(target.id, key);
    if (state) state = withoutText(state, target.id);
    status = "Message text deleted.";
    options.ondeleted();
    refresh.requestPriority("all");
    return true;
  }

  async function jumpTo(messageId: string): Promise<boolean> {
    const available = byId.has(messageId) || (await loadAround(messageId));
    if (!available) return false;
    await tick();
    const element = document.getElementById(`msg-${messageId}`);
    if (!element) return false;
    const reduced = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    movedAt = performance.now();
    element.scrollIntoView({
      behavior: reduced ? "auto" : "smooth",
      block: "center",
    });
    element.focus({ preventScroll: true });
    scrolled();
    highlightedId = messageId;
    if (highlightTimer !== undefined) clearTimeout(highlightTimer);
    highlightTimer = setTimeout(() => {
      if (highlightedId === messageId) highlightedId = null;
    }, HIGHLIGHT_MS);
    return true;
  }

  function setEndMarker(element: HTMLSpanElement | undefined): void {
    endObserver?.disconnect();
    endObserver = null;
    endMarker = element;
    if (!element) {
      endVisible = false;
      return;
    }
    endObserver = new IntersectionObserver(([entry]) => {
      endVisible = Boolean(entry?.isIntersecting);
    });
    endObserver.observe(element);
  }

  function dispose(): void {
    disposed = true;
    stopRefreshRequests();
    refresh.dispose();
    sendersRefresh.dispose();
    endObserver?.disconnect();
    endObserver = null;
    if (highlightTimer !== undefined) clearTimeout(highlightTimer);
  }

  return {
    get state() {
      return state;
    },
    get conversation() {
      return conversation;
    },
    get senders() {
      return senders;
    },
    get missing() {
      return missing;
    },
    get error() {
      return error;
    },
    get status() {
      return status;
    },
    get earlier() {
      return earlier;
    },
    get newer() {
      return newer;
    },
    get firstNew() {
      return firstNew;
    },
    get atEnd() {
      return atEnd;
    },
    get endVisible() {
      return endVisible;
    },
    get waiting() {
      return waiting;
    },
    get shown() {
      return shown;
    },
    get byId() {
      return byId;
    },
    get highlightedId() {
      return highlightedId;
    },
    setRegion(element) {
      region = element;
    },
    setEndMarker,
    setAtEnd,
    noteMoved() {
      movedAt = performance.now();
    },
    stay,
    follow,
    reload,
    refreshBackground,
    refreshSenders,
    loadEarlier,
    loadNewer,
    loadAround,
    markRead,
    send,
    react,
    cancel,
    deleteMessage,
    jumpTo,
    isReacting(messageId, emoji) {
      return Boolean(reactionPending[reactionKey(messageId, emoji)]);
    },
    isCanceling(commandId) {
      return Boolean(cancelPending[commandId]);
    },
    reactionError(messageId) {
      return reactionErrors[messageId] ?? "";
    },
    fail,
    setConversation(next) {
      conversation = next;
    },
    setStatus(text) {
      status = text;
    },
    dispose,
  };
}
