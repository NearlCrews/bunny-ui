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
  arrange,
  fromPages,
  indexById,
  isNew,
  lastSequence,
  reaches,
  type ThreadState,
  withEarlier,
  withMessage,
  withRead,
} from "./thread";
import type { ThreadStore } from "./thread-store-types";

/** A reader this close to the end follows new messages. */
export const END_DISTANCE = 96;
/** After a key, the wheel, or a finger moved the list, nothing pulls it back this long. */
const MOVING_MS = 500;
const HIGHLIGHT_MS = 1600;
const MAX_REFRESH_PAGES = 10;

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

export function createThreadStore(
  options: CreateThreadStoreOptions,
): ThreadStore {
  const own = options.conversationId;
  let conversation = $state.raw<Conversation | null>(null);
  let state = $state.raw<ThreadState | null>(null);
  let senders = $state.raw<MessageSenders | null>(null);
  let missing = $state(false);
  let error = $state("");
  let status = $state("");
  let earlier = $state(false);
  let newer = $state(false);
  let loadingAround = $state(false);
  let readBefore = $state<number | null>(null);
  let atEnd = $state(true);
  let endVisible = $state(false);
  let reactionPending = $state.raw<Record<string, true>>({});
  let cancelPending = $state.raw<Record<string, true>>({});
  let reactionErrors = $state.raw<Record<string, string>>({});
  let highlightedId = $state<string | null>(null);

  let depth = 1;
  let reading = 0;
  let movedAt = -MOVING_MS;
  let disposed = false;
  let region: HTMLDivElement | undefined;
  let endMarker: HTMLSpanElement | undefined;
  let endObserver: IntersectionObserver | null = null;
  let highlightTimer: ReturnType<typeof setTimeout> | undefined;

  const view = $derived(arrange(state?.messages ?? []));
  const firstNew = $derived(
    readBefore === null
      ? undefined
      : view.shown.find((message) => isNew(message, readBefore ?? 0))?.id,
  );
  const waiting = $derived(
    atEnd
      ? 0
      : view.shown.filter((message) =>
          isNew(message, conversation?.read_sequence ?? 0),
        ).length,
  );
  const byId = $derived(indexById(state?.messages ?? []));

  function fail(failure: unknown): string {
    if (isUnauthorized(failure)) options.onexpired();
    return isUnauthorized(failure) || isPermissionDenied(failure)
      ? ""
      : errorMessage(failure);
  }

  function scrolled(): void {
    if (region)
      atEnd =
        region.scrollHeight - region.scrollTop - region.clientHeight <
        END_DISTANCE;
  }

  function stay(): void {
    if (!region) return;
    if (performance.now() - movedAt < MOVING_MS) scrolled();
    else region.scrollTop = region.scrollHeight;
  }

  async function follow(): Promise<void> {
    await tick();
    atEnd = true;
    depth = 1;
    if (region) region.scrollTop = region.scrollHeight;
  }

  const refresh = new CoalescedRefresh<"all">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      try {
        let [page, radios] = await Promise.all([
          messagesApi.page(own, null, signal),
          options.canSend()
            ? messagesApi.senders(own, signal).catch((failure) => {
                if (isPermissionDenied(failure)) return null;
                throw failure;
              })
            : null,
        ]);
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
        if (signal.aborted) return;
        const next = fromPages(
          messages,
          page.next_before,
          atEnd ? null : state,
        );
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
          senders = radios;
          missing = false;
          error = "";
        }, [() => region]);
        options.onchanged(known);
        await tick();
        if (first) await follow();
        else if (atEnd && (arrived || region?.scrollHeight !== height)) stay();
      } catch (failure) {
        if (signal.aborted) return;
        if (failure instanceof ApiError && failure.status === 404) {
          missing = true;
          state = null;
        } else error = fail(failure);
      }
    },
  });

  const stopRefreshRequests = onRefreshRequested(() => reload());

  function reload(deleted = false): void {
    if (deleted && state) state = { messages: [], before: null, after: null };
    if (!options.canSend()) senders = null;
    refresh.requestPriority("all");
  }

  function refreshBackground(): void {
    if (state) refresh.requestBackground("all");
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
      const page = await messagesApi.page(own, { after: state.after });
      if (disposed || !state) return;
      state = {
        ...fromPages([...state.messages, ...page.messages], state.before),
        after: null,
      };
      error = "";
    } catch (failure) {
      if (!disposed) error = fail(failure);
    } finally {
      newer = false;
    }
  }

  async function loadAround(messageId: string): Promise<boolean> {
    if (loadingAround) return false;
    if (byId.has(messageId)) return true;
    loadingAround = true;
    try {
      const page = await messagesApi.page(own, { around: messageId });
      if (disposed) return false;
      state = fromPages(page.messages, page.next_before);
      conversation = withRead(
        page.conversation,
        conversation?.read_sequence ?? 0,
        state.messages,
      );
      options.onchanged(conversation);
      error = "";
      return state.messages.some((item) => item.id === messageId);
    } catch (failure) {
      if (!disposed) error = fail(failure);
      return false;
    } finally {
      loadingAround = false;
    }
  }

  async function loadLatest(): Promise<void> {
    depth = 1;
    reload();
    await follow();
  }

  function sent(message: Message): void {
    if (disposed || !state) return;
    state = withMessage(state, message);
    void follow();
    refresh.requestPriority("all");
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

  function setReactionError(messageId: string, text: string): void {
    const { [messageId]: _removed, ...rest } = reactionErrors;
    reactionErrors = text ? { ...rest, [messageId]: text } : rest;
  }

  async function react(
    message: Message,
    emoji: string,
    sourceId: string,
  ): Promise<boolean> {
    const pendingKey = reactionKey(message.id, emoji);
    if (reactionPending[pendingKey] || !senders) return false;
    reactionPending = { ...reactionPending, [pendingKey]: true };
    setReactionError(message.id, "");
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
      if (text) setReactionError(message.id, text);
      return false;
    } finally {
      const { [pendingKey]: _done, ...rest } = reactionPending;
      reactionPending = rest;
    }
  }

  async function cancel(commandId: string): Promise<boolean> {
    if (cancelPending[commandId]) return false;
    cancelPending = { ...cancelPending, [commandId]: true };
    status = "";
    let ok = false;
    try {
      await messagesApi.cancel(commandId, crypto.randomUUID());
      status = "Message canceled.";
      ok = true;
    } catch (failure) {
      status = fail(failure);
    } finally {
      const { [commandId]: _done, ...rest } = cancelPending;
      cancelPending = rest;
    }
    refresh.requestPriority("all");
    return ok;
  }

  async function deleteMessage(target: Message, key: string): Promise<boolean> {
    await messagesApi.deleteMessage(target.id, key);
    if (state)
      state = withMessage(state, {
        ...target,
        text: null,
        text_state: "deleted",
      });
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
    element.scrollIntoView({
      behavior: reduced ? "auto" : "smooth",
      block: "center",
    });
    element.focus({ preventScroll: true });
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
    endObserver?.disconnect();
    endObserver = null;
    if (highlightTimer !== undefined) clearTimeout(highlightTimer);
  }

  return {
    get conversationId() {
      return own;
    },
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
    get loadingAround() {
      return loadingAround;
    },
    get readBefore() {
      return readBefore;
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
      return view.shown;
    },
    get tapbacks() {
      return view.tapbacks;
    },
    get byId() {
      return byId;
    },
    get reactionPending() {
      return reactionPending;
    },
    get cancelPending() {
      return cancelPending;
    },
    get reactionErrors() {
      return reactionErrors;
    },
    get highlightedId() {
      return highlightedId;
    },
    setRegion(element) {
      region = element;
    },
    setEndMarker,
    setAtEnd(value) {
      atEnd = value;
    },
    noteMoved() {
      movedAt = performance.now();
    },
    stay,
    follow,
    reload,
    refreshBackground,
    loadEarlier,
    loadNewer,
    loadAround,
    loadLatest,
    markRead,
    send,
    react,
    cancel,
    deleteMessage,
    jumpTo,
    isReacting(messageId, emoji) {
      if (emoji !== undefined)
        return Boolean(reactionPending[reactionKey(messageId, emoji)]);
      const prefix = JSON.stringify([messageId, ""]).slice(0, -3);
      return Object.keys(reactionPending).some((item) =>
        item.startsWith(prefix),
      );
    },
    isCanceling(commandId) {
      return Boolean(cancelPending[commandId]);
    },
    reactionError(messageId) {
      return reactionErrors[messageId] ?? "";
    },
    clearReactionError(messageId) {
      setReactionError(messageId, "");
    },
    setConversation(next) {
      conversation = next;
    },
    setStatus(text) {
      status = text;
    },
    dispose,
  };
}
