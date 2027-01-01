import { tick } from "svelte";
import {
  ApiError,
  errorMessage,
  isPermissionDenied,
  isUnauthorized,
  mayHaveArrived,
} from "../../shared/api";
import { elementById, keepFocus } from "../../shared/focus";
import { pluralize } from "../../shared/format";
import {
  type Conversation,
  type Message,
  type MessagePage,
  type MessagePageOptions,
  type MessageReaction,
  type MessageSenders,
  messagesApi,
  type ReadPosition,
} from "../../shared/messages-api";
import {
  CoalescedRefresh,
  LIVE_BACKGROUND_DELAY,
  onRefreshRequested,
} from "../../shared/pending-refresh";
import { newAttempt, type SendAttempt } from "./draft";
import { conversationTitle } from "./labels";
import {
  covers,
  type DeletedCopyTarget,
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
  withReplies,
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
  scrollTops?: () => Record<string, number>;
  onchanged: (conversation: Conversation) => void;
  ondeleted: (target: DeletedCopyTarget) => void;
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
  markConversationRead(): Promise<boolean>;
  /** Go to the oldest reply that waits for this person, and count it as reviewed. */
  showReply(): Promise<void>;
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
  let firstUnreadId = $state<string | null>(null);
  let openedUnread = $state(false);
  let atEnd = $state(true);
  let endVisible = $state(false);
  let reactionPending = $state.raw<Record<string, true>>({});
  let cancelPending = $state.raw<Record<string, true>>({});
  let reactionErrors = $state.raw<Record<string, string>>({});
  let highlightedId = $state<string | null>(null);

  let replaceController: AbortController | null = null;
  let jumpSerial = 0;
  let depth = 1;
  let loadedEarlier = false;
  let reading = 0;
  let reviewing = 0;
  /** A message that the service does not have any more. */
  let lost = "";
  let movedAt = -MOVING_MS;
  let anchoredAt = 0;
  let anchoredScrollTop = 0;
  let skipNextStay = false;
  let disposed = false;
  let region: HTMLDivElement | undefined;
  let endMarker: HTMLSpanElement | undefined;
  let endObserver: IntersectionObserver | null = null;
  let highlightTimer: ReturnType<typeof setTimeout> | undefined;

  const shown = $derived(state?.messages ?? []);
  const firstNew = $derived(
    firstUnreadId ??
      (readBefore === null
        ? undefined
        : shown.find((message) => isNew(message, readBefore ?? 0))?.id),
  );
  const waiting = $derived(atEnd ? 0 : Math.max(conversation?.unread ?? 0, 0));
  const byId = $derived(indexById(shown));

  function fail(failure: unknown): string {
    if (isUnauthorized(failure)) options.onexpired();
    return isUnauthorized(failure) || isPermissionDenied(failure)
      ? ""
      : errorMessage(failure);
  }

  function saveScrollPosition(): void {
    const map = options.scrollTops?.();
    if (!map || !region || !state) return;
    if (atEnd || state.after || depth !== 1 || loadedEarlier) delete map[own];
    else map[own] = region.scrollTop;
  }

  /** The end of the list is the end of the conversation only when nothing newer is left to load. */
  function setAtEnd(value: boolean): void {
    const next = value && !state?.after;
    atEnd = next;
    if (next) depth = 1;
    if (
      openedUnread &&
      next &&
      region &&
      (movedAt > anchoredAt || region.scrollTop > anchoredScrollTop + 4)
    ) {
      openedUnread = false;
    }
    saveScrollPosition();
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

  /** Scroll a child inside the message history only, without moving outer shell containers. */
  function scrollChildIntoRegion(
    child: Element,
    align: "start" | "center",
    smooth = false,
  ): void {
    if (!region) return;
    const containerRect = region.getBoundingClientRect();
    const childRect = child.getBoundingClientRect();
    const delta =
      align === "center"
        ? childRect.top -
          containerRect.top -
          (containerRect.height - childRect.height) / 2
        : childRect.top - containerRect.top - 8;
    const top = Math.max(0, region.scrollTop + delta);
    if (smooth) region.scrollTo({ top, behavior: "smooth" });
    else region.scrollTop = top;
  }

  async function anchorUnread(): Promise<void> {
    await tick();
    if (!region) return;
    const anchor = document.getElementById("unread-anchor");
    if (anchor) {
      const target = anchor.previousElementSibling ?? anchor;
      movedAt = performance.now();
      scrollChildIntoRegion(target, "start");
    }
    anchoredAt = performance.now();
    anchoredScrollTop = region.scrollTop;
    const visibleEnd =
      !state?.after &&
      region.clientHeight > 0 &&
      region.scrollHeight - region.scrollTop - region.clientHeight <
        END_DISTANCE;
    atEnd = visibleEnd;
    if (visibleEnd) {
      openedUnread = false;
      markRead();
    }
  }

  /** Take an answer of the service, which can be older than the last confirmed positions. */
  function accepted(
    next: Conversation,
    messages: readonly Message[],
  ): Conversation {
    const read = withRead(next, conversation?.read_sequence ?? 0, messages);
    return conversation ? withReplies(read, conversation.replies_to_you) : read;
  }

  /** Show another part of the conversation. Messages between two parts are never missing. */
  async function replaceWith(part?: MessagePageOptions): Promise<boolean> {
    replaceController?.abort();
    const controller = new AbortController();
    replaceController = controller;
    try {
      const page = await messagesApi.page(own, part, controller.signal);
      if (disposed || controller.signal.aborted) return false;
      state = fromPages(page.messages, page.next_before, null, page.next_after);
      conversation = accepted(page.conversation, state.messages);
      depth = 1;
      loadedEarlier = false;
      error = "";
      options.onchanged(conversation);
      return true;
    } catch (failure) {
      if (disposed || controller.signal.aborted) return false;
      if (failure instanceof ApiError && failure.code === "message_not_found")
        lost = part?.around ?? "";
      error = fail(failure);
      return false;
    } finally {
      if (replaceController === controller) replaceController = null;
    }
  }

  async function follow(): Promise<void> {
    openedUnread = false;
    if (state?.after && !(await replaceWith())) return;
    await tick();
    atEnd = true;
    depth = 1;
    if (region) region.scrollTop = region.scrollHeight;
    saveScrollPosition();
    markRead();
  }

  interface ReadAgain {
    conversation: Conversation;
    firstUnread: string | null;
    state: ThreadState;
  }

  async function readEnd(signal: AbortSignal): Promise<ReadAgain> {
    const firstLoad = state === null;
    let page = await messagesApi.page(
      own,
      firstLoad ? { anchor: "unread" } : null,
      signal,
    );
    const newest = page.conversation;
    const firstUnread = page.first_unread_id;
    const after = page.next_after;
    const messages = [...page.messages];
    let pages = 1;
    if (!firstLoad) {
      for (
        ;
        page.next_before &&
        pages < MAX_REFRESH_PAGES &&
        (atEnd ? pages < depth : !reaches(messages, state));
        pages += 1
      ) {
        page = await messagesApi.page(own, page.next_before, signal);
        messages.push(...page.messages);
      }
    }
    if (pages === 1 && (firstLoad || atEnd)) loadedEarlier = false;
    return {
      conversation: newest,
      firstUnread,
      state: fromPages(
        messages,
        page.next_before,
        atEnd || firstLoad ? null : state,
        after,
      ),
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
      {
        around: middle,
        limit: Math.min(WINDOW_LIMIT, Math.max(window.messages.length, 50)),
      },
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
      firstUnread: first.first_unread_id,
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
        const { conversation: newest, firstUnread, state: next } = read;
        const first = state === null;
        if (first && firstUnread) {
          readBefore = newest.read_sequence;
          firstUnreadId = firstUnread;
          openedUnread = true;
        } else if (!newest.unread) {
          openedUnread = false;
        } else if (firstUnread && !firstUnreadId) {
          firstUnreadId = firstUnread;
        }
        const known = accepted(newest, next.messages);
        const arrived =
          lastSequence(next.messages) !== lastSequence(state?.messages ?? []);
        const height = region?.scrollHeight;
        const suppressStay = skipNextStay;
        skipNextStay = false;
        await keepFocus(() => {
          state = next;
          conversation = known;
          missing = false;
          error = "";
        }, [() => region]);
        options.onchanged(known);
        await tick();
        if (first) {
          if (openedUnread) await anchorUnread();
          else {
            const savedTop = options.scrollTops?.()[own];
            if (savedTop !== undefined && region && !next.after) {
              movedAt = performance.now();
              region.scrollTop = savedTop;
              scrolled();
            } else {
              await follow();
            }
          }
        } else if (
          !suppressStay &&
          !next.after &&
          atEnd &&
          (arrived || region?.scrollHeight !== height)
        )
          stay();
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

  const confirmed = (
    known: Conversation,
    position: ReadPosition,
  ): Conversation =>
    withReplies(
      {
        ...withRead(known, position.sequence, state?.messages ?? []),
        replies_to_you: position.replies_to_you,
      },
      known.replies_to_you,
    );

  function markRead(force = false): void {
    if (!conversation || !state || state.after) return;
    if (
      !force &&
      (openedUnread ||
        !atEnd ||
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
        conversation = confirmed(conversation, position);
        if (conversation.unread === 0) openedUnread = false;
        options.onchanged(conversation);
      },
      () => {
        if (reading === sequence) reading = 0;
      },
    );
  }

  async function markConversationRead(): Promise<boolean> {
    if (!conversation) return false;
    const sequence = Math.max(
      conversation.latest_sequence,
      lastSequence(state?.messages ?? []),
    );
    openedUnread = false;
    if (
      sequence <= conversation.read_sequence &&
      !conversation.replies_to_you.count
    ) {
      status = `Marked ${conversationTitle(conversation)} as read.`;
      return true;
    }
    reading = sequence;
    try {
      const position = await messagesApi.read(own, sequence, sequence);
      if (disposed || !conversation) return false;
      conversation = confirmed(conversation, position);
      status = `Marked ${conversationTitle(conversation)} as read.`;
      options.onchanged(conversation);
      return true;
    } catch (failure) {
      if (reading === sequence) reading = 0;
      if (!disposed) error = fail(failure);
      return false;
    }
  }

  /** The oldest reply that waits for this person was on the screen, or is gone. */
  async function reviewReply(): Promise<void> {
    const { next_id, next_sequence } = conversation?.replies_to_you ?? {};
    if (!conversation || !next_sequence || next_sequence <= reviewing) return;
    reviewing = next_sequence;
    try {
      const position = await messagesApi.read(
        own,
        conversation.read_sequence,
        next_sequence,
      );
      if (disposed || !conversation) return;
      const next = confirmed(conversation, position);
      await keepFocus(() => {
        conversation = next;
        options.onchanged(next);
      }, [elementById(`msg-${next_id}`), () => region]);
    } catch (failure) {
      reviewing = 0;
      if (!disposed) error = fail(failure);
    }
  }

  async function showReply(): Promise<void> {
    const id = conversation?.replies_to_you.next_id;
    if (!id) return;
    const found = await jumpTo(id);
    if (!found) {
      if (lost !== id) return;
      error = "";
    }
    await reviewReply();
    // The next one takes the place of a reply that is gone.
    if (!found && !error && !disposed) await showReply();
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
      loadedEarlier = true;
      saveScrollPosition();
      error = "";
      if (page.messages.length)
        status = `Loaded ${pluralize(page.messages.length, "earlier message")}.`;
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
      if (page.messages.length)
        status = `Loaded ${pluralize(page.messages.length, "newer message")}.`;
      movedAt = performance.now();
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
    if (message.tapback) {
      skipNextStay = true;
      movedAt = performance.now();
      refresh.requestPriority("all");
    } else {
      openedUnread = false;
      void follow().then(() => {
        markRead(true);
        refresh.requestPriority("all");
      });
    }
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
    options.ondeleted({
      kind: "message",
      id: target.id,
      textState: "deleted",
      conversationId: own,
      sequence: target.sequence,
    });
    refresh.requestPriority("all");
    return true;
  }

  async function jumpTo(messageId: string): Promise<boolean> {
    const token = ++jumpSerial;
    if (byId.has(messageId)) {
      replaceController?.abort();
    } else if (!(await loadAround(messageId))) {
      return false;
    }
    if (disposed || token !== jumpSerial) return false;
    await tick();
    if (disposed || token !== jumpSerial) return false;
    const element = document.getElementById(`msg-${messageId}`);
    if (!element) return false;
    const reduced = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    movedAt = performance.now();
    scrollChildIntoRegion(element, "center", !reduced);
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
    saveScrollPosition();
    disposed = true;
    replaceController?.abort();
    replaceController = null;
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
      if (openedUnread && atEnd && !state?.after) {
        openedUnread = false;
        markRead();
      }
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
    markConversationRead,
    reviewReply,
    showReply,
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
