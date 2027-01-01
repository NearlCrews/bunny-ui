/* eslint-disable svelte/prefer-svelte-reactivity -- A new map replaces the old one, so nothing has to watch its entries. */

import { onDestroy, tick, untrack } from "svelte";
import type { Place, Placing } from "../../rendering/contracts";
import { readShowAll, storeShowAll } from "../../rendering/traffic-visibility";
import type { WorkspaceSource } from "../../shared/analysis-session";
import {
  api,
  errorMessage,
  isUnauthorized,
  MutationKey,
  request,
} from "../../shared/api";
import {
  FRESHNESS_INTERVAL_MS,
  LIVE_BACKGROUND_DELAY,
  onRefreshRequested,
  PendingRefresh,
} from "../../shared/pending-refresh";
import type { AttentionItem } from "../../shared/rules-api";
import { fromLocalInput } from "../../shared/time-input";
import type { Snapshot } from "../../shared/types";
import {
  type PendingWatch,
  WatchConfirmations,
  type WatchObservation,
} from "../../shared/watch-confirmations";
import { emptyCommandDraft } from "./command-draft";
import { evaluateWorkspaceEmptyStates } from "./empty-states";
import { heardWithin, wideRange } from "./heard-within";
import { emptyIdentityLinks } from "./identity-link-draft";
import { emptyIdentityReview } from "./identity-review";
import { resolveNodeDisplay } from "./labels";
import type { RequestedNeighbors } from "./neighbor-evidence";
import { isCut, withRadio } from "./one-radio";
import { openedRadio } from "./opened-radio";
import {
  countActiveFilters,
  emptyFilters,
  hasExplicitRange,
  type MeshView,
  utcRange,
  type WorkspaceFilters,
} from "./query";
import { findLooks } from "./radio-words";
import type {
  RadioTool,
  Selection,
  Traffic,
  Workspace,
  WorkspaceLink,
  WorkspaceNode,
} from "./types";
import { unseenWatches, WatchReader } from "./watch-read";
import {
  buildWorkspaceScene,
  sanitizeWorkspaceFilters,
  toFilterDraft,
  type WorkspaceContext,
  workspaceApiQuery,
  workspaceContextKey,
  workspaceHref,
} from "./workspace-context";

interface MeshOptions {
  snapshot: () => Snapshot | null;
  /** Open alerts, which name the radios that need a look. */
  alerts: () => readonly AttentionItem[];
  canObserve: () => boolean;
  canManage: () => boolean;
  context: () => WorkspaceContext;
  oncontextchange: (next: WorkspaceContext, mode?: "push" | "replace") => void;
  onrefresh: () => void;
  onexpired: () => void;
}

export type MeshState = ReturnType<typeof createMeshState>;

/**
 * What the map and every page about radios show: one filtered result, one
 * selection, and one pause. It lives as long as the signed-in application, so
 * the map stays while the panel changes. Create it while a component starts.
 */
export function createMeshState(options: MeshOptions) {
  const initialContext = untrack(options.context);
  const initialFilters = sanitizeWorkspaceFilters(initialContext.filters);
  /** Focus moves only inside the panel. */
  const region = (): HTMLElement | null => document.getElementById("main");

  let result = $state.raw<Workspace | null>(null);
  let dataContextKey = $state("");
  let appliedFilters = $state<WorkspaceFilters>(initialFilters);
  let draft = $state<WorkspaceFilters>(toFilterDraft(initialFilters));
  const heard = $derived(Number(appliedFilters.heard));
  let selection = $state<Selection>(initialContext.selection);
  /** Only the drawing uses it. The panel and the address follow the selection. */
  let opened = $state(openedRadio(null, initialContext.selection, null));
  /** Everything about one radio, for a mesh that is too large for one answer. */
  let about = $state.raw<{
    id: string;
    /** The filters that the answer belongs to. */
    key: string;
    found: Workspace;
  } | null>(null);
  /** The radio whose answer failed. */
  let missed = $state("");
  /** The radio whose answer is on its way. */
  let asking = $state("");
  /** The radio that the list of links is about. */
  let linksOf = $state("");
  /** The list stays under the page of a line, so the opened radio comes first. */
  const wantedId = $derived(
    selection?.kind === "node" ? selection.id : (opened ?? linksOf),
  );
  let returnTool: {
    id: string;
    tool: RadioTool | "fleet";
    scroll?: number | undefined;
    opener: Element | null;
  } | null = null;
  let focusRadio: { id: string; opener: Element | null } | null = null;
  const data = $derived.by(() => {
    const all =
      result &&
      about?.id === wantedId &&
      about.key === dataContextKey &&
      isCut(result)
        ? withRadio(result, about.found)
        : result;
    return all && heard ? heardWithin(all, heard) : all;
  });
  let revision = $state(0);
  let paused = $state(false);
  let identityDraft = $state(emptyIdentityReview(""));
  let commandDraft = $state(emptyCommandDraft(""));
  let linkDraft = $state(emptyIdentityLinks(""));
  let loading = $state(true);
  let explicitLoading = $state(true);
  let failure = $state("");
  let filterError = $state("");
  $effect(() => {
    const id = selection?.kind === "node" ? selection.id : "";
    if (identityDraft.nodeId !== id) {
      identityDraft = emptyIdentityReview(id);
      commandDraft = emptyCommandDraft(id);
      linkDraft = emptyIdentityLinks(id);
    }
  });
  let cached = $state.raw<{
    node: WorkspaceNode | null;
    link: WorkspaceLink | null;
    packet: Traffic | null;
  }>({ node: null, link: null, packet: null });
  let selectionRange = $state.raw<Workspace["range"] | null>(null);
  let showAllLinks = $state(readShowAll());
  let requestedNeighbors = $state.raw(new Map<string, RequestedNeighbors>());
  let actionStatus = $state("");
  let requesting = $state<string | null>(null);
  let queued = $state<Record<string, PendingWatch>>({});

  let activeQuery = workspaceApiQuery(initialFilters);
  let listResetGeneration = 0;
  let lastSnapshot: Snapshot | null = null;
  let lastSyncedContextKey = workspaceContextKey({
    filters: initialFilters,
    selection: initialContext.selection,
  });
  let generation = 0;
  let disposed = false;
  let ownRefresh = false;
  let lastReadFailed = false;
  let confirmedWatch: {
    id: string;
    watched: boolean;
    generation: number;
  } | null = null;
  let focusOrigin: HTMLElement | null = null;
  let reloadWaiters: Array<() => void> = [];
  const mutation = new MutationKey();

  const query = $derived(workspaceApiQuery(appliedFilters));
  const explicitRange = $derived(hasExplicitRange(query));
  const activeFilterCount = $derived(countActiveFilters(appliedFilters));
  const node = $derived(
    selection?.kind === "node"
      ? retained(data?.nodes, selection.id, cached.node)
      : null,
  );
  const link = $derived(
    selection?.kind === "link"
      ? retained(data?.links, selection.id, cached.link)
      : null,
  );
  const packet = $derived(
    selection?.kind === "packet"
      ? retained(data?.traffic, selection.id, cached.packet)
      : null,
  );
  const outside = $derived(
    selection !== null &&
      asking !== selection.id &&
      !(
        selection.kind === "node"
          ? data?.nodes
          : selection.kind === "link"
            ? data?.links
            : data?.traffic
      )?.some((item) => item.id === selection?.id),
  );
  const selectionOpen = $derived(
    selection !== null &&
      (data !== null || node !== null || link !== null || packet !== null),
  );
  const selectionUnavailable = $derived(
    selection !== null && data !== null && !node && !link && !packet,
  );
  const nodesById = $derived(
    new Map(data?.nodes.map((item) => [item.id, item])),
  );
  const pending = $derived(
    node !== null && (requesting === node.id || node.id in queued),
  );
  const looks = $derived(data ? findLooks(data, options.alerts()) : new Map());
  const scene = $derived(
    buildWorkspaceScene(
      data,
      selection?.kind === "link" ? opened : (node?.id ?? null),
      showAllLinks,
      looks,
      link?.id ?? null,
      selection?.tool === "connections" ? selection.id : null,
      !paused && !explicitRange,
      requestedNeighbors,
      result?.links.length,
    ),
  );
  const emptyStates = $derived(
    data
      ? evaluateWorkspaceEmptyStates({
          data,
          snapshot: options.snapshot(),
          activeFilterCount,
          explicitRange,
          canManage: options.canManage(),
        })
      : null,
  );

  const canPlace = $derived(!paused && !outside && options.canManage());
  /** An own radio that did not report where it is. */
  const unplaced = $derived(
    (canPlace &&
      data?.nodes.find((item) => item.own_source_id && !item.position)) ||
      null,
  );
  /** The radio that a press on the map can put somewhere. */
  const placing = $derived<Placing | null>(
    selection?.tool === "place" ? (canPlace ? node : null) : unplaced,
  );
  /** Where a person pressed for a radio. The page of its place saves it. */
  let wanted = $state.raw<{ id: string; place: Place } | null>(null);
  // Without that page, nothing may move the radio later.
  $effect(() => {
    if (wanted && !(selection?.tool === "place" && selection.id === wanted.id))
      wanted = null;
  });

  function settleReloadWaiters(): void {
    if (!reloadWaiters.length) return;
    const waiters = reloadWaiters;
    reloadWaiters = [];
    for (const resolveWaiter of waiters) resolveWaiter();
  }

  function reloadWorkspace(): Promise<void> {
    if (disposed || paused || !options.canObserve()) return Promise.resolve();
    return new Promise((resolveWaiter) => {
      reloadWaiters.push(resolveWaiter);
      revision += 1;
    });
  }

  /** The selected object in a result, or the retained one if it is the same object. */
  function retained<T extends { id: string }>(
    items: T[] | undefined,
    id: string,
    previous: T | null,
  ): T | null {
    return (
      items?.find((item) => item.id === id) ??
      (previous?.id === id ? previous : null)
    );
  }

  function cacheSelectionFromWorkspace(
    result: Workspace,
    current: Selection,
  ): void {
    if (!current) return;
    const { kind, id } = current;
    const items =
      kind === "node"
        ? result.nodes
        : kind === "link"
          ? result.links
          : result.traffic;
    if (items.some((item) => item.id === id)) selectionRange = result.range;
    else if (cached[kind]?.id !== id) selectionRange = null;
    cached = {
      node:
        kind === "node" ? retained(result.nodes, id, cached.node) : cached.node,
      link:
        kind === "link" ? retained(result.links, id, cached.link) : cached.link,
      packet:
        kind === "packet"
          ? retained(result.traffic, id, cached.packet)
          : cached.packet,
    };
  }

  /** The line is looked up first, because the opened radio can bring it along. */
  function changeSelection(next: Selection): void {
    opened = openedRadio(
      opened,
      next,
      next?.kind === "link"
        ? retained(data?.links, next.id, cached.link)
        : null,
    );
    selection = next;
  }

  function commitContext(
    nextFilters: WorkspaceFilters,
    nextSelection: Selection,
    mode: "push" | "replace" = "push",
  ): void {
    const cleanFilters = sanitizeWorkspaceFilters(nextFilters);
    const nextContext: WorkspaceContext = {
      filters: cleanFilters,
      selection: nextSelection,
    };
    changeSelection(nextSelection);
    appliedFilters = cleanFilters;
    lastSyncedContextKey = workspaceContextKey(nextContext);
    options.oncontextchange(nextContext, mode);
  }

  const confirmations = new WatchConfirmations({
    changed: (value) => {
      queued = value;
    },
    settled: (id, result) => {
      if (selection?.kind === "node" && selection.id === id)
        actionStatus =
          result === "confirmed"
            ? "Saved."
            : `BunnyUI could not confirm the change. ${outside ? "Clear the filters to try again." : "Try again."}`;
    },
    refresh: () => {
      ownRefresh = true;
      options.onrefresh();
      ownRefresh = false;
      revision += 1;
    },
  });

  /**
   * A confirmed change can remove the node from a filtered result. The retained
   * node then keeps the confirmed value, and its evidence stays unchanged. A
   * read that started before the confirmation can still hold the earlier value.
   */
  function keepConfirmedWatch(started: number): void {
    if (
      !confirmedWatch ||
      started > confirmedWatch.generation ||
      cached.node?.id !== confirmedWatch.id
    )
      return;
    cached = {
      ...cached,
      node: { ...cached.node, watched: confirmedWatch.watched },
    };
  }

  function observeWatch(observation: WatchObservation): boolean {
    const id = cached.node?.id;
    const change = id === undefined ? undefined : queued[id];
    const confirmed = confirmations.observe(observation);
    if (id !== undefined && change && !(id in queued)) {
      confirmedWatch = { id, watched: change.desired, generation };
      keepConfirmedWatch(generation);
    }
    return confirmed;
  }

  const watchReader = new WatchReader((observation) => {
    if (observeWatch(observation)) scheduler.triggerImmediate();
  });

  function workspaceFocusOrigin(): {
    element: HTMLElement;
    selection: boolean;
  } | null {
    const focused = document.activeElement;
    if (!(focused instanceof HTMLElement) || !region()?.contains(focused))
      return null;
    return {
      element: focused,
      selection: Boolean(focused.closest('[data-testid="mesh-selection"]')),
    };
  }

  function restoreRemovedActionFocus(
    origin: ReturnType<typeof workspaceFocusOrigin>,
  ): void {
    if (!origin) return;
    void tick().then(() => {
      if (
        disposed ||
        origin.element.isConnected ||
        document.activeElement !== document.body
      )
        return;
      if (origin.selection) {
        void focusSelection();
      } else {
        region()?.querySelector<HTMLElement>("#page-heading")?.focus({
          preventScroll: true,
        });
      }
    });
  }

  const scheduler = new PendingRefresh(
    async ({ signal, reason }) => {
      const currentQuery = activeQuery;
      const currentResetGeneration = listResetGeneration;
      const current = ++generation;
      loading = true;
      if (reason === "explicit") {
        const origin = workspaceFocusOrigin();
        explicitLoading = true;
        failure = "";
        restoreRemovedActionFocus(origin);
      }
      try {
        const wide = wideRange(heard, currentQuery, result);
        const found = await request<Workspace>(
          `/workspace${currentQuery || wide ? `?${currentQuery}${wide}` : ""}`,
          { signal },
        );
        if (!disposed && !paused && !signal.aborted && current === generation) {
          // Focus can move while the request runs, including to a heading that
          // this result replaces.
          const origin = workspaceFocusOrigin();
          result = found;
          dataContextKey = `${currentQuery}#${currentResetGeneration}`;
          failure = "";
          lastReadFailed = false;
          cacheSelectionFromWorkspace(found, selection);
          keepConfirmedWatch(current);
          // A bounded snapshot can omit the node that this result includes.
          observeWatch(found);
          restoreRemovedActionFocus(origin);
        }
      } catch (error) {
        if (disposed || signal.aborted || current !== generation) return;
        lastReadFailed = true;
        if (isUnauthorized(error)) options.onexpired();
        else failure = errorMessage(error);
      } finally {
        if (!disposed && current === generation) {
          loading = false;
          explicitLoading = false;
          settleReloadWaiters();
        }
      }
    },
    { backgroundDelay: LIVE_BACKGROUND_DELAY },
  );

  /** Observations that were read with a permission must not outlive it. */
  function forgetObservations(): void {
    generation += 1;
    scheduler.cancel();
    result = about = null;
    requestedNeighbors = new Map();
    cached = { node: null, link: null, packet: null };
    selectionRange = null;
    confirmedWatch = null;
    paused = loading = explicitLoading = false;
    failure = actionStatus = "";
    settleReloadWaiters();
  }

  // An explicit stream refresh can return the same cursor, so it is signaled
  // separately from snapshot changes.
  const stopRefreshRequests = onRefreshRequested(() => {
    if (!paused && !ownRefresh && options.canObserve())
      scheduler.triggerImmediate();
  });

  $effect(() => {
    const context = options.context();
    const incomingKey = workspaceContextKey(context);
    if (incomingKey === lastSyncedContextKey) return;
    untrack(() => {
      lastSyncedContextKey = incomingKey;
      const cleanFilters = sanitizeWorkspaceFilters(context.filters);
      const queryChanged =
        workspaceApiQuery(cleanFilters) !== workspaceApiQuery(appliedFilters);
      changeSelection(context.selection);
      appliedFilters = cleanFilters;
      draft = toFilterDraft(cleanFilters);
      filterError = "";
      actionStatus = "";
      if (context.selection && data) {
        cacheSelectionFromWorkspace(data, context.selection);
      }
      if (queryChanged) {
        listResetGeneration += 1;
        if (!paused) revision += 1;
      }
    });
  });

  $effect(() => {
    const currentQuery = query;
    const refresh = revision;
    if (!options.canObserve()) {
      untrack(forgetObservations);
      return;
    }
    if (paused) {
      untrack(() => scheduler.cancel());
      return;
    }
    void refresh;
    untrack(() => {
      activeQuery = currentQuery;
      lastSnapshot = options.snapshot();
      scheduler.triggerExplicit();
    });
  });

  $effect(() => {
    const id = wantedId;
    if (!id || paused || !result || !isCut(result) || appliedFilters.node)
      return;
    const controller = new AbortController();
    const query = untrack(
      () => `${activeQuery}${wideRange(heard, activeQuery, result)}`,
    );
    const key = untrack(() => dataContextKey);
    if (untrack(() => about?.id !== id || about.key !== key)) asking = id;
    request<Workspace>(
      `/workspace?${query ? `${query}&` : ""}node=${encodeURIComponent(id)}`,
      { signal: controller.signal },
    )
      .then(
        (found) => {
          if (controller.signal.aborted) return;
          about = { id, key, found };
          missed = "";
        },
        (error: unknown) => {
          // The next answer for the whole mesh asks again.
          if (controller.signal.aborted) return;
          if (isUnauthorized(error)) options.onexpired();
          else missed = id;
        },
      )
      .finally(() => {
        if (!controller.signal.aborted) asking = "";
      });
    return () => {
      controller.abort();
      asking = "";
    };
  });

  // This runs before the background check so that a confirmation's immediate
  // refresh also covers the snapshot that confirmed it.
  $effect(() => {
    const latest = options.snapshot();
    if (!latest || !Object.keys(queued).length) return;
    untrack(() => {
      if (!observeWatch(latest) || paused || !options.canObserve()) return;
      // The snapshot confirmed the change, so show it without the live delay.
      lastSnapshot = latest;
      scheduler.triggerImmediate();
    });
  });

  // A filtered result can lose the node because its change succeeded. When the
  // bounded snapshot omits the node too, only a read of that node can confirm.
  $effect(() => {
    watchReader.update(
      paused || !options.canManage() || !options.canObserve()
        ? {}
        : unseenWatches(queued, options.snapshot()),
      appliedFilters,
    );
  });

  $effect(() => {
    const latest = options.snapshot();
    if (paused || !options.canObserve()) return;
    if (!latest || latest === lastSnapshot) return;
    const previousCursor = lastSnapshot?.cursor;
    lastSnapshot = latest;
    untrack(() => {
      // Nothing was projected since the displayed result. Only its relative
      // time window and freshness labels can age, so the limit is longer.
      const unchanged =
        !lastReadFailed &&
        (latest.cursor === previousCursor || latest.cursor === data?.cursor);
      scheduler.triggerBackground(unchanged ? FRESHNESS_INTERVAL_MS : 0);
    });
  });

  onDestroy(() => {
    disposed = true;
    settleReloadWaiters();
    stopRefreshRequests();
    scheduler.dispose();
    watchReader.dispose();
    confirmations.dispose();
  });

  function applyFilters(): boolean {
    if (paused) return false;
    try {
      const range =
        draft.since || draft.until
          ? utcRange(
              fromLocalInput(draft.since) ?? data?.range.since ?? "",
              fromLocalInput(draft.until) ?? data?.range.until ?? "",
            )
          : { since: "", until: "" };
      commitContext(
        { ...draft, ...range, heard: appliedFilters.heard },
        selection,
        "push",
      );
      listResetGeneration += 1;
      filterError = "";
      revision += 1;
      return true;
    } catch (error) {
      filterError =
        error instanceof Error ? error.message : "Choose a valid time range.";
      return false;
    }
  }

  /** Hides radios at once. Only more than a day needs another answer. */
  function showHeard(hours: string): void {
    if (paused) return;
    const wide = Math.max(heard, Number(hours)) > 24;
    commitContext({ ...appliedFilters, heard: hours }, selection, "replace");
    draft.heard = hours;
    if (wide) revision += 1;
  }

  function clearFilters(): void {
    if (paused) return;
    const origin = workspaceFocusOrigin();
    if (origin?.selection) {
      region()?.querySelector<HTMLElement>("#mesh-inspector-heading")?.focus({
        preventScroll: true,
      });
    }
    draft = emptyFilters();
    commitContext(emptyFilters(), selection, "push");
    listResetGeneration += 1;
    filterError = "";
    revision += 1;
    restoreRemovedActionFocus(origin);
  }

  function pauseView(): void {
    paused = !paused;
    if (paused) {
      generation += 1;
      scheduler.cancel();
      loading = false;
      explicitLoading = false;
      settleReloadWaiters();
    }
  }

  async function focusSelection(): Promise<void> {
    const opener = document.activeElement;
    await tick();
    if (disposed) return;
    const heading = document.getElementById("mesh-inspector-heading");
    if (heading) heading.focus({ preventScroll: true });
    else if (
      (selection?.kind === "node" && !selection.tool) ||
      selection?.kind === "link"
    )
      focusRadio = { id: selection.id, opener };
  }

  function focusRadioHeading(id: string, heading: HTMLElement): void {
    const pending = focusRadio;
    focusRadio = null;
    if (
      pending?.id === id &&
      (document.activeElement === document.body ||
        document.activeElement === pending.opener)
    )
      heading.focus({ preventScroll: true });
  }

  function select(
    kind: "node" | "link" | "packet",
    id: string,
    /** A radio that a search found outside of the loaded list. */
    found: WorkspaceNode | null = null,
  ): void {
    const active =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    if (
      active &&
      !active.closest('[data-testid="mesh-selection"]') &&
      !active.closest("dialog")
    ) {
      focusOrigin = active;
    }
    cached = {
      node:
        kind === "node"
          ? (data?.nodes.find((item) => item.id === id) ?? found)
          : cached.node,
      link:
        kind === "link"
          ? (data?.links.find((item) => item.id === id) ?? null)
          : cached.link,
      packet:
        kind === "packet"
          ? (data?.traffic.find((item) => item.id === id) ?? null)
          : cached.packet,
    };
    selectionRange = data?.range ?? null;
    actionStatus = "";
    commitContext(appliedFilters, { kind, id }, "push");
    void focusSelection();
  }

  function restoreFocus(target: HTMLElement | null): void {
    // A short window hides the list and its heading, but never the panel.
    for (const item of [
      target,
      document.getElementById("page-heading"),
      document.getElementById("main"),
    ]) {
      item?.focus({ preventScroll: true });
      if (item && document.activeElement === item) return;
    }
  }

  function closeSelection(): void {
    const closed = selection;
    commitContext(appliedFilters, null, "push");
    void tick().then(() => {
      if (disposed) return;
      // A radio that was opened from its address has a row in the list too.
      const row =
        closed?.kind === "node"
          ? document.querySelector<HTMLElement>(
              `.mesh-page-list [data-node-id="${CSS.escape(closed.id)}"]`,
            )
          : null;
      restoreFocus(focusOrigin?.isConnected ? focusOrigin : row);
    });
  }

  const toolHref = (view: MeshView, tool: RadioTool): string =>
    workspaceHref(view, {
      filters: appliedFilters,
      selection: selection && { ...selection, tool },
    });

  const selectionHref = (
    view: MeshView,
    kind: "node" | "link",
    id: string,
  ): string =>
    workspaceHref(view, { filters: appliedFilters, selection: { kind, id } });

  function openTool(tool: RadioTool): void {
    if (selection?.kind !== "node") return;
    commitContext(appliedFilters, { ...selection, tool }, "push");
    void focusSelection();
  }

  function put(id: string, place: Place): void {
    wanted = { id, place };
    if (selection?.kind !== "node" || selection.id !== id) select("node", id);
    openTool("place");
  }

  /** Close what is open: a page of a radio first, and then the radio. */
  function back(): void {
    const tool = selection?.tool;
    if (!selection || !tool) {
      closeSelection();
      return;
    }
    const { kind, id } = selection;
    returnTool = { id, tool, opener: document.activeElement };
    commitContext(appliedFilters, { kind, id }, "push");
  }

  function takeToolFocus(id: string) {
    const pending = returnTool;
    returnTool = null;
    return pending?.id === id ? pending : null;
  }

  async function watch(): Promise<void> {
    if (!node || !options.canManage() || paused || pending || outside) return;
    const id = node.id;
    const body = { id, watched: !node.watched };
    const baseline = data?.cursor ?? "";
    requesting = id;
    try {
      await api.watch(id, body.watched, mutation.forBody(body));
      if (disposed) return;
      confirmations.add(id, body.watched, baseline);
      actionStatus = "Saving…";
      mutation.reset();
      revision += 1;
    } catch (error) {
      if (!disposed) {
        if (isUnauthorized(error)) options.onexpired();
        else actionStatus = errorMessage(error);
      }
    } finally {
      if (!disposed) requesting = null;
    }
  }

  /** Something is wrong with this radio, and what BunnyUI recorded can explain it. */
  const firstLook = $derived.by<WorkspaceSource["look"]>(() => {
    const item = data?.nodes.find(
      ({ id, own_source_id }) => looks.has(id) && !own_source_id,
    );
    const look = item && looks.get(item.id);
    return look ? { id: item.id, name: item.name, text: look.text } : null;
  });
  /** What a question about the current view needs. */
  const source = $derived<WorkspaceSource | null>(
    data
      ? {
          filters: appliedFilters,
          node,
          link,
          look: firstLook,
          range: explicitRange || paused ? data.range : null,
          paused,
          sources: data.options.sources,
          nodes: data.nodes,
          links: data.links,
          nodeName: (id) => resolveNodeDisplay(id, nodesById, "node").name,
        }
      : null,
  );

  return {
    get data() {
      return data;
    },
    get dataContextKey() {
      return dataContextKey;
    },
    get paused() {
      return paused;
    },
    get loading() {
      return loading;
    },
    get explicitLoading() {
      return explicitLoading;
    },
    get failure() {
      return failure;
    },
    get filterError() {
      return filterError;
    },
    get selection() {
      return selection;
    },
    get selectionOpen() {
      return selectionOpen;
    },
    get selectionUnavailable() {
      return selectionUnavailable;
    },
    get selectionRange() {
      return selectionRange;
    },
    get node() {
      return node;
    },
    get link() {
      return link;
    },
    get packet() {
      return packet;
    },
    get outside() {
      return outside;
    },
    get pending() {
      return pending;
    },
    get actionStatus() {
      return actionStatus;
    },
    get query() {
      return query;
    },
    get explicitRange() {
      return explicitRange;
    },
    /** The radio whose own answer failed, so that some of its links may be missing. */
    get missed() {
      return missed;
    },
    set linksOf(id: string) {
      linksOf = id;
    },
    get activeFilterCount() {
      return activeFilterCount;
    },
    get looks() {
      return looks;
    },
    get unplaced() {
      return unplaced;
    },
    get wanted() {
      return wanted;
    },
    set wanted(next) {
      wanted = next;
    },
    get placing() {
      return placing;
    },
    get scene() {
      return scene;
    },
    get emptyStates() {
      return emptyStates;
    },
    get source() {
      return source;
    },
    get draft() {
      return draft;
    },
    set draft(next) {
      draft = next;
    },
    get identityDraft() {
      return identityDraft;
    },
    set identityDraft(next) {
      identityDraft = next;
    },
    get commandDraft() {
      return commandDraft;
    },
    set commandDraft(next) {
      commandDraft = next;
    },
    get linkDraft() {
      return linkDraft;
    },
    set linkDraft(next) {
      linkDraft = next;
    },
    /** Every known connection, only the near ones, or null to let the size decide. */
    showAll(next: boolean | null): void {
      showAllLinks = next;
      storeShowAll(next);
    },
    retry: () => {
      revision += 1;
    },
    reload: reloadWorkspace,
    noteRequestedNeighbors(reporter: string, reply: RequestedNeighbors) {
      if (
        disposed ||
        paused ||
        !options.canObserve() ||
        (requestedNeighbors.get(reporter)?.at ?? 0) >= reply.at
      )
        return;
      const next = new Map(requestedNeighbors);
      next.delete(reporter);
      next.set(reporter, reply);
      if (next.size > 100) {
        const oldest = next.keys().next().value;
        if (oldest !== undefined) next.delete(oldest);
      }
      requestedNeighbors = next;
      scheduler.triggerImmediate();
    },
    get heard() {
      return appliedFilters.heard;
    },
    showHeard,
    applyFilters,
    clearFilters,
    pause: pauseView,
    select,
    closeSelection,
    toolHref,
    selectionHref,
    openTool,
    takeToolFocus,
    rememberFleetOpener(id: string, scroll?: number): void {
      returnTool = {
        id,
        tool: "fleet",
        opener: document.activeElement,
        scroll,
      };
    },
    focusRadioHeading,
    put,
    back,
    watch,
  };
}
