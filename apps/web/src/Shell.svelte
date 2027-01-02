<script lang="ts">
  import { onMount, tick, untrack } from "svelte";
  import { connectionLine } from "./features/mesh/connection";
  import MeshMap from "./features/mesh/MeshMap.svelte";
  import MeshPanel from "./features/mesh/MeshPanel.svelte";
  import { createMeshState } from "./features/mesh/mesh-state.svelte";
  import {
    emptyWorkspaceContext,
    isWorkspaceView,
    parseWorkspaceUrl,
    summarizeCollectionHealth,
    type WorkspaceContext,
    workspaceHref,
  } from "./features/mesh/workspace-context";
  import type { MessageSessionHolder } from "./features/messages/session";
  import type { RuleRoute } from "./shared/rule-route";
  import type { RuleDrafts, RuleSuggestion } from "./features/rules/draft";
  import { createPacketView } from "./features/mesh/packets/packet-view.svelte";
  import {
    backFrom,
    childId,
    opensTall,
    PAGES,
    PLACES,
    placeOf,
    type Route,
    routeFor,
  } from "./routes";
  import { type AnalysisSession, newSession } from "./shared/analysis-session";
  import { createAttention } from "./shared/attention.svelte";
  import { BASEMAP_STORAGE_KEY, readBasemap } from "./shared/basemap";
  import { sentenceCase } from "./shared/format";
  import { pageHeading, restoreFocusToHeading } from "./shared/focus";
  import type { Place } from "./rendering/contracts";
  import {
    fleetViewHref,
    historicalFleetView,
    isPlainClick,
  } from "./shared/navigation";
  import { withRetry } from "./shared/with-retry";
  import type { Identity, Snapshot } from "./shared/types";
  import { type UpdateState, updatesApi } from "./shared/updates-api";
  import { type WebName, webNameApi } from "./shared/web-name-api";
  import { createMessageChangeTracker } from "./shared/message-change";
  import { isUnauthorized, onWritten, request } from "./shared/api";
  import {
    CoalescedRefresh,
    LIVE_BACKGROUND_DELAY,
    onRefreshRequested,
  } from "./shared/pending-refresh";
  import { createUnsaved } from "./shared/unsaved";
  import AccessDenied from "./ui/AccessDenied.svelte";
  import ConfirmDialog from "./ui/ConfirmDialog.svelte";
  import ConnectionNotice from "./ui/ConnectionNotice.svelte";
  import FeatureBoundary from "./ui/FeatureBoundary.svelte";
  import LazyFeature from "./ui/LazyFeature.svelte";
  import Panel, { type PanelLink } from "./ui/Panel.svelte";

  const loadAccess = () => import("./features/access/Access.svelte");
  const loadStorage = () => import("./features/storage/Storage.svelte");
  const loadPlugins = () => import("./features/Plugins.svelte");
  const loadRules = () => import("./features/rules/Rules.svelte");
  const loadMessages = () => import("./features/messages/Messages.svelte");
  const loadConnections = () =>
    import("./features/connections/ConnectionsRoute.svelte");
  const loadSources = () => import("./features/sources/Sources.svelte");
  const loadPhone = () => import("./features/sources/PhoneApp.svelte");
  const loadAnalysis = () => import("./features/analysis/AnalysisRoute.svelte");
  const loadAlerts = () => import("./features/attention/Alerts.svelte");
  const loadPackets = () =>
    import("./features/mesh/packets/LatestPackets.svelte");
  const loadPacketFeed = () =>
    withRetry(() => import("./features/mesh/packets/PacketFeed.svelte")).catch(
      (error: unknown) => {
        packets.failure =
          "This part of BunnyUI could not load. Reload the page.";
        throw error;
      },
    );
  const loadFleet = () => import("./features/fleet/Fleet.svelte");
  const loadSavedMessages = () =>
    import("./features/messages/SavedMessages.svelte");
  const loadAppearance = () => import("./features/settings/Appearance.svelte");
  const loadAccount = () => import("./features/settings/Account.svelte");
  const loadInstallation = () => import("./features/settings/installation");
  const loadSettings = () => import("./features/settings/Settings.svelte");

  let {
    owner,
    active,
    snapshot,
    streamState,
    streamStopped,
    streamDetail,
    permissionRevision,
    messageRevision,
    signingOut,
    error,
    onsignout,
    onrefresh,
    onidentity,
    onexpired,
  }: {
    owner: Identity;
    /** False while the session has to be renewed. */
    active: boolean;
    snapshot: Snapshot | null;
    streamState: string;
    /** Live updates failed and have not returned. */
    streamStopped: boolean;
    streamDetail: string;
    permissionRevision: number;
    messageRevision: number;
    signingOut: boolean;
    error: string;
    onsignout: () => void;
    onrefresh: () => void;
    /** Reads the permissions again. Only an explicit request can restore one. */
    onidentity: (restore: boolean) => void;
    onexpired: () => void;
  } = $props();

  /** At another address, this browser already reaches BunnyUI from outside. */
  const isLocal = /^(127\.|localhost$)/.test(location.hostname);
  const initialRoute = routeFor(location.pathname);
  const initial = isWorkspaceView(initialRoute)
    ? parseWorkspaceUrl(location.search)
    : { context: emptyWorkspaceContext(), sanitized: false };

  let path = $state(location.pathname);
  let historicalFleet = $state(historicalFleetView(location.search));
  let context = $state.raw<WorkspaceContext>(initial.context);
  let tall = $state(startsTall(location.pathname));
  let listTall = opensTall(location.pathname);
  let minimized = $state(false);
  let fleetOrigin = $state<{ target: string; back: PanelLink } | null>(null);
  let advancedOpen = $state(false);
  let ruleName = $state("");
  let ruleDrafts = $state<RuleDrafts>({});
  let messageSession = $state<MessageSessionHolder>({ current: null });
  let unreadMessages = $state(0);
  /** What an administrator can install. Unknown until the first answer. */
  let updates = $state.raw<UpdateState | null>(null);
  /** The address for other devices, which only an administrator can see. */
  let webName = $state.raw<WebName | null>(null);
  let wideViewport = $state(matchMedia("(min-width: 48rem)").matches);
  let analysis = $state<AnalysisSession>(newSession());
  /** What an answer suggested as a rule. The rule builder takes it once. */
  let ruleSuggestion = $state.raw<RuleSuggestion | null>(null);
  let basemap = $state(readBasemap());

  const route = $derived(routeFor(path));
  const page = $derived(PAGES[route]);
  const ownerPage = $derived(route === "fleet" && path.split("/").length > 4);
  const inPhone = $derived(
    route !== "not-found" && path.startsWith(PAGES.phone.path),
  );
  const permissions = $derived(owner.permissions);
  const isAdmin = $derived(permissions.includes("admin"));
  const canObserve = $derived(permissions.includes("observe:read"));
  const canReadMessages = $derived(permissions.includes("messages:read"));
  const canOpenStorage = $derived(isAdmin || canObserve);
  const canAnalyze = $derived(
    canObserve && permissions.includes("analysis:use"),
  );
  const health = $derived(summarizeCollectionHealth(snapshot));
  const ruleRequests = $derived(
    canObserve && active && !!snapshot?.rule_sent_at,
  );
  const attention = createAttention(() => onexpired());
  const unreadRefresh = new CoalescedRefresh<"unread">({
    backgroundDelay: LIVE_BACKGROUND_DELAY,
    priorityConflict: "abort",
    execute: async ({ signal }) => {
      try {
        const result = await request<{ unread_total: number }>(
          "/conversations?limit=1",
          { signal },
        );
        if (!signal.aborted && canReadMessages)
          unreadMessages = result.unread_total;
      } catch (failure) {
        if (!signal.aborted && isUnauthorized(failure)) onexpired();
      }
    },
  });

  const mesh = createMeshState({
    snapshot: () => snapshot,
    alerts: () => attention.current?.items ?? [],
    canObserve: () => canObserve,
    canManage: () => isAdmin,
    context: () => context,
    oncontextchange: updateContext,
    onrefresh: () => onrefresh(),
    onexpired: () => onexpired(),
  });

  const packets = createPacketView();
  const unsaved = createUnsaved(".app-panel-content");
  onWritten(unsaved.written);
  /** A press on the map that waits for an answer, because text would be lost. */
  let pressed = $state.raw<{ action?: string; open: () => void } | null>(null);
  const onJson = () => route === "rule-json" || route === "rule-new-json";
  const leaveLabel = () => (onJson() ? "Discard JSON" : "Leave page");
  const leavingText = (pathname: string): boolean =>
    pathname !== path && unsaved.any(pathname);
  const accessNotice = { text: "" };

  const selectionOpen = $derived(isWorkspaceView(route) && mesh.selectionOpen);
  const newVersion = $derived(
    isAdmin && updates?.notice ? updates.releases[0]?.version : undefined,
  );
  /** How many things in Settings wait for an administrator. */
  const notices = $derived(
    Number(!!newVersion) + Number(isAdmin && !!webName?.notice),
  );
  const places = $derived<PanelLink[]>(
    PLACES.map((place) => ({
      label: PAGES[place].title,
      href: hrefOf(place),
      current: placeOf(route) === place,
      ...(place === "messages" && unreadMessages > 0
        ? {
            badge: unreadMessages > 99 ? "99+" : String(unreadMessages),
            badgeLabel: "unread",
          }
        : {}),
      ...(place === "settings" && notices
        ? { badge: String(notices), badgeLabel: "to look at" }
        : {}),
    })),
  );
  const panelAlert = $derived(
    canObserve && (attention.current?.total || attention.failed)
      ? attention.summary
      : "",
  );
  const back = $derived.by((): PanelLink | null => {
    if (selectionOpen && isWorkspaceView(route) && mesh.selection?.tool) {
      const { kind, id } = mesh.selection;
      return {
        label: mesh.node?.name ?? "Radio",
        href: workspaceHref(route, { ...context, selection: { kind, id } }),
      };
    }
    if (selectionOpen && isWorkspaceView(route))
      return {
        label: page.title,
        href: workspaceHref(route, { ...context, selection: null }),
      };
    if (ownerPage) {
      const details = path.split("/").slice(0, 4).join("/");
      if (!canObserve)
        return path.startsWith(details + "/activity/")
          ? {
              label: "Radio name",
              href: fleetViewHref(details + "/settings/name", historicalFleet),
            }
          : { label: "Settings", href: PAGES.settings.path };
      return {
        label: "Radio details",
        href: fleetViewHref(details, historicalFleet),
      };
    }
    if (canObserve && path === fleetOrigin?.target) return fleetOrigin.back;
    // On wide screens the conversation list stays visible beside the open thread.
    if (route === "messages" && wideViewport) return null;
    const target = backFrom(path);
    if (!target) return null;
    // An open item leads to its list, not to itself.
    // A page below one item has no fixed address, so its parent is one part up.
    const href =
      target === route
        ? page.path
        : hrefOf(target) || path.slice(0, path.lastIndexOf("/"));
    return {
      label: target === "rule" && ruleName ? ruleName : PAGES[target].title,
      href,
    };
  });

  const connection = $derived(
    streamStopped
      ? {
          text: "Live updates stopped",
          detail: "BunnyUI tries again.",
          onrefresh: refreshAll,
        }
      : // The steps say themselves how the new connection does.
        route === "connect"
        ? { text: "" }
        : connectionLine(snapshot, health),
  );
  /** Nothing new can arrive, so the pages show times of day instead of ages. */
  const frozen = $derived(
    streamStopped ||
      ((health.kind === "attention" || health.kind === "stopped") &&
        health.activeCount === 0 &&
        Boolean(snapshot?.sources.length)),
  );

  const settingsRows = $derived([
    ...(newVersion
      ? [row("updates", `BunnyUI ${newVersion} is available`)]
      : []),
    row("sources", health.label),
    row(
      "alerts",
      canObserve
        ? sentenceCase(attention.summary) ||
            (attention.current?.alerts_offer &&
            permissions.includes("rules:manage")
              ? "Ready to turn on"
              : "Nothing needs a look")
        : "Radios that need a look",
    ),
    row("phone", "Use the Meshtastic app with your radio"),
    ...(isAdmin && webName ? [row("devices", webName.title)] : []),
    ...(permissions.includes("messages:read")
      ? [row("saved-messages", "How long BunnyUI keeps their text")]
      : []),
    row("appearance", "Colors, units, and map"),
    row("account", owner.username),
    ...(isAdmin && updates && !newVersion
      ? [row("updates", `BunnyUI ${updates.installed}`)]
      : []),
  ]);
  const advancedRows = $derived([
    ...(canObserve
      ? [row("fleet", "Connections, firmware, and last heard")]
      : []),
    row("traffic", "Every packet that BunnyUI received"),
    row("links", "Who heard whom"),
    row("topology", "The mesh as a graph"),
    row("rules", "What BunnyUI does on its own"),
    ...(canOpenStorage
      ? [row("storage", "Space, history, and downloads")]
      : []),
    ...(isAdmin
      ? [row("analysis-settings", "Models, spending, and forecasts")]
      : []),
    ...(isAdmin ? [row("access", "Keys for other programs")] : []),
    ...(canObserve ? [row("plugins", "What BunnyUI can connect to")] : []),
  ]);

  /** A page of one radio is a form or a long list. Its place is chosen on the map. */
  function needsHeight({ selection }: WorkspaceContext): boolean {
    return Boolean(selection?.tool) && selection?.tool !== "place";
  }

  /** The pages in Settings start at their full height too. */
  function startsTall(target: string): boolean {
    return (
      opensTall(target) ||
      (isWorkspaceView(routeFor(target)) && needsHeight(context))
    );
  }

  function refreshAll(): void {
    onrefresh();
    onidentity(true);
  }

  function row(target: Route, detail: string) {
    return { title: PAGES[target].title, detail, href: hrefOf(target) };
  }

  function hrefOf(target: Route): string {
    if (isWorkspaceView(target)) return workspaceHref(target, context);
    // Ask returns to the open question, as the other places keep their work.
    if (target === "analysis" && analysis.threadId)
      return `/analysis/${analysis.threadId}`;
    return PAGES[target].path;
  }

  const currentUrl = (): string => `${location.pathname}${location.search}`;

  function setWorkspaceContext(next: WorkspaceContext): void {
    const selection = next.selection;
    if (selection && !context.selection) listTall = tall;
    if (!selection && context.selection) tall = listTall;
    else if (
      selection?.tool ||
      (selection?.kind === "node" &&
        (selection.id !== context.selection?.id || context.selection?.tool))
    )
      tall = needsHeight(next);
    context = next;
  }

  function updateContext(
    next: WorkspaceContext,
    mode: "push" | "replace" = "push",
  ): void {
    setWorkspaceContext(next);
    if (!isWorkspaceView(route)) return;
    const target = workspaceHref(route, next);
    if (target === currentUrl()) return;
    if (mode === "replace") history.replaceState(null, "", target);
    else history.pushState(null, "", target);
  }

  async function showTop(moveFocus: boolean): Promise<void> {
    await tick();
    document.querySelector(".app-panel-content")?.scrollTo(0, 0);
    if (moveFocus) pageHeading()?.focus({ preventScroll: true });
  }

  /** Where the open page is in the history of the browser. Older browsers do not say. */
  let pageIndex = 0;
  const historyIndex = (): number =>
    (window as Partial<Window>).navigation?.currentEntry?.index ?? 0;
  $effect(() => {
    void path;
    pageIndex = historyIndex();
  });

  function visit(target: string, moveFocus = true): void {
    if (target !== path && onJson() && unsaved.any()) {
      pressed = {
        action: leaveLabel(),
        open: () => showPage(target, moveFocus),
      };
      return;
    }
    showPage(target, moveFocus);
  }

  function showPage(target: string, moveFocus: boolean): void {
    const [pathname = "/map", search] = target.split("?", 2);
    const next = routeFor(pathname);
    if (pathname === PAGES.fleet.path) fleetOrigin = null;
    if (
      next === "fleet" &&
      route !== "fleet" &&
      pathname !== PAGES.fleet.path
    ) {
      fleetOrigin =
        isWorkspaceView(route) && context.selection?.kind === "node"
          ? {
              target: pathname,
              back: {
                label: mesh.node?.name ?? "Radio",
                href: workspaceHref(route, context),
              },
            }
          : null;
    }
    if (next === "catalog") {
      location.assign(target);
      return;
    }
    if (isWorkspaceView(next) && search !== undefined)
      context = parseWorkspaceUrl(search).context;
    const url = isWorkspaceView(next) ? hrefOf(next) : target;
    if (url !== currentUrl()) history.pushState(null, "", url);
    path = pathname;
    historicalFleet = historicalFleetView(search);
    minimized = false;
    tall = startsTall(pathname);
    void showTop(moveFocus);
  }

  function navigate(event: MouseEvent, href: string): void {
    if (!isPlainClick(event)) return;
    event.preventDefault();
    follow(href || "/map");
  }

  function goBack(event: MouseEvent): void {
    if (!isPlainClick(event) || !back) return;
    event.preventDefault();
    leave();
  }

  /** The way back, which asks when text would be lost. */
  function leave(): void {
    if (selectionOpen) ask(mesh.back, leaveLabel());
    else if (back) follow(back.href);
  }

  /** A page that closes itself goes at once. A followed link asks when text would be lost. */
  function follow(target: string): void {
    const open = (): void => showPage(target, true);
    if (leavingText(target.split("?")[0] ?? ""))
      pressed = { action: leaveLabel(), open };
    else open();
  }

  /** A link that no page handled itself. Without this, it loads the application again. */
  function followLink(event: MouseEvent): void {
    const link =
      event.target instanceof Element ? event.target.closest("a") : null;
    const href = link?.getAttribute("href") ?? "";
    if (
      !event.defaultPrevented &&
      !link?.target &&
      routeFor(href.split("?")[0] ?? "") !== "not-found"
    )
      navigate(event, href);
  }

  function selectOnMap(kind: "node" | "link", id: string, tool?: "key"): void {
    context = { ...context, selection: { kind, id, tool } };
    showPage("/map", true);
  }

  /** The map answers a press on every page, and asks first when text would be lost. */
  function ask(open: () => void, action?: string): void {
    if (unsaved.any()) pressed = { open, action };
    else open();
  }

  const pick = (kind: "node" | "link", id: string): void =>
    ask(
      () => openPressed(kind, id),
      kind === "link" ? "Open the line" : undefined,
    );

  /** For the radio that is open, a press only replaces its own coordinates. */
  function put(id: string, place: Place): void {
    const run = (): void => {
      minimized = false;
      mesh.put(id, place);
    };
    if (mesh.node?.id === id) run();
    else ask(run);
  }

  function openPressed(kind: "node" | "link", id: string): void {
    minimized = false;
    if (isWorkspaceView(route)) mesh.select(kind, id);
    else selectOnMap(kind, id);
    tall = false;
  }

  function clearSelection(): void {
    if (minimized) return;
    if (matchMedia("(max-width: 47.999rem)").matches) {
      minimized = true;
      return;
    }
    if (selectionOpen && mesh.selection?.kind !== "packet")
      ask(mesh.closeSelection, "Close selection");
  }

  function leaveForMap(): void {
    const open = pressed?.open;
    pressed = null;
    open?.();
  }

  function explain(): void {
    // A send that is still on its way keeps this object, and finds it changed.
    Object.assign(analysis, { threadId: null, scope: null, takeView: true });
    visit("/analysis");
  }

  function draftRule(template: string, nodeId: string | null): void {
    ruleSuggestion = { template, nodeId };
    visit("/rules/new");
  }

  async function skipToMain(event: MouseEvent): Promise<void> {
    if (!minimized) return;
    event.preventDefault();
    minimized = false;
    await tick();
    document.getElementById("main")?.focus({ preventScroll: true });
  }

  async function skipToNodeList(event: MouseEvent): Promise<void> {
    event.preventDefault();
    minimized = false;
    if (mesh.selectionOpen) mesh.closeSelection();
    tall = true;
    await tick();
    // Closing a selection moves the focus first.
    await tick();
    // An empty mesh has no list.
    (
      document.getElementById("mesh-node-list-anchor") ??
      document.getElementById("page-heading")
    )?.focus();
  }

  function pressKey(event: KeyboardEvent): void {
    if (
      event.key !== "Escape" ||
      event.defaultPrevented ||
      !active ||
      minimized ||
      !(selectionOpen || (back && inPhone && route !== "phone")) ||
      document.querySelector("dialog[open]") ||
      (event.target instanceof Element &&
        event.target.closest("input, textarea, select"))
    )
      return;
    event.preventDefault();
    leave();
  }

  // The stream reports rule and source changes. Its timer also covers a silent engine.
  $effect(() => {
    void snapshot;
    if (canObserve) untrack(() => attention.update());
  });

  // The service asks GitHub at most every 6 hours, and only while somebody looks.
  $effect(() => {
    if (!isAdmin || !active) return;
    const read = (): void => {
      // The pages in Settings say what failed.
      void updatesApi.state().then(
        (next) => (updates = next),
        () => undefined,
      );
      void webNameApi.state().then(
        (next) => (webName = next),
        () => undefined,
      );
    };
    read();
    const timer = setInterval(read, 6 * 3_600_000);
    return () => clearInterval(timer);
  });

  const messageChanges = createMessageChangeTracker(
    untrack(() => messageRevision),
  );
  $effect(() => {
    if (!canReadMessages) {
      unreadRefresh.reset();
      unreadMessages = 0;
      messageChanges.reset();
      return;
    }
    untrack(() => {
      if (route !== "messages") unreadRefresh.requestPriority("unread");
    });
  });
  $effect(() => {
    if (
      messageChanges.check(snapshot?.messages_cursor, messageRevision) &&
      canReadMessages &&
      active &&
      route !== "messages"
    )
      untrack(() => unreadRefresh.requestBackground("unread"));
  });

  // A view of the mesh, and the control that has the focus, goes with its permission.
  let couldObserve = untrack(() => canObserve);
  $effect(() => {
    const lost = couldObserve && !canObserve;
    couldObserve = canObserve;
    if (!lost) return;
    packets.forget();
    void restoreFocusToHeading();
  });

  onMount(() => {
    if (initial.sanitized && isWorkspaceView(initialRoute))
      history.replaceState(null, "", workspaceHref(initialRoute, context));
    let leaving = false;
    const pop = (): void => {
      if (!leaving && onJson() && path === location.pathname) return;
      if (!leaving && leavingText(location.pathname)) {
        // Return to the page, and go the same way again after the answer.
        const steps = historyIndex() - pageIndex || -1;
        history.go(-steps);
        pressed = {
          action: leaveLabel(),
          open: () => {
            leaving = true;
            history.go(steps);
          },
        };
        return;
      }
      leaving = false;
      const next = routeFor(location.pathname);
      // The sheet keeps its height while a radio or a conversation closes.
      const moved = next !== route;
      path = location.pathname;
      historicalFleet = historicalFleetView(location.search);
      minimized = false;
      if (isWorkspaceView(next)) {
        const parsed = parseWorkspaceUrl(location.search);
        setWorkspaceContext(parsed.context);
        if (parsed.sanitized)
          history.replaceState(null, "", workspaceHref(next, context));
      }
      if (moved) tall = startsTall(path);
      void showTop(true);
    };
    const storage = (event: StorageEvent): void => {
      if (event.key === BASEMAP_STORAGE_KEY || event.key === null)
        basemap = readBasemap();
    };
    const wideQuery = matchMedia("(min-width: 48rem)");
    wideViewport = wideQuery.matches;
    const onWideChange = (event: MediaQueryListEvent): void => {
      wideViewport = event.matches;
    };
    wideQuery.addEventListener("change", onWideChange);
    const stopUnreadRefresh = onRefreshRequested(() => {
      if (canReadMessages && route !== "messages")
        unreadRefresh.requestPriority("unread");
    });
    window.addEventListener("popstate", pop);
    window.addEventListener("storage", storage);
    return () => {
      wideQuery.removeEventListener("change", onWideChange);
      window.removeEventListener("popstate", pop);
      window.removeEventListener("storage", storage);
      stopUnreadRefresh();
      unreadRefresh.dispose();
      attention.dispose();
      packets.forget();
    };
  });
</script>

<svelte:head>
  <title>{route === "rule" && ruleName ? ruleName : page.title} · BunnyUI</title
  >
</svelte:head>
<svelte:window
  onkeydown={pressKey}
  onclick={followLink}
  oninput={unsaved.note}
  onsubmit={unsaved.submit}
/>

{#snippet needsMap()}
  {@render denied(
    "This page needs an account that can see radios and the map.",
  )}
{/snippet}
{#snippet denied(text: string)}
  <h1 id="page-heading" tabindex="-1">{page.title}</h1>
  <AccessDenied onrecheck={refreshAll}>{text}</AccessDenied>
{/snippet}

<div
  class="app-shell"
  inert={!active || undefined}
  data-testid="foundation-workspace"
  data-route={route}
  data-stream-state={streamState}
  data-snapshot-cursor={snapshot?.cursor ?? ""}
>
  <div class="skip-links">
    <a class="skip-link" href="#main" onclick={skipToMain}>Skip to content</a>
    {#if route === "map" || route === "nodes" || route === "topology"}<a
        class="skip-link"
        href="#mesh-node-list-anchor"
        onclick={skipToNodeList}
      >
        Skip to the radios
      </a>{/if}
  </div>
  <Panel
    {places}
    alert={panelAlert}
    alertsHref={hrefOf("alerts")}
    {back}
    mark={notices ? `${notices} to look at` : ""}
    wide={page.wide && !selectionOpen}
    bind:tall
    bind:minimized
    onnavigate={navigate}
    onback={goBack}
  >
    {#snippet notice()}
      <ConnectionNotice
        state={health.kind}
        attentionCount={health.attentionCount}
        {...connection}
        onnavigate={navigate}
      />
    {/snippet}
    {#if error}<p class="field-error shell-error" role="status">{error}</p>{/if}
    {#if isWorkspaceView(route) && !canObserve}
      {@render needsMap()}
    {:else if isWorkspaceView(route)}
      <FeatureBoundary id="core.workspace" title={page.title} heading>
        <MeshPanel
          {mesh}
          {packets}
          view={route}
          title={page.title}
          canManage={isAdmin}
          canCommand={permissions.includes("radio:command")}
          canSend={permissions.includes("messages:send")}
          {frozen}
          live={`Live updates: ${streamState}. ${streamDetail}`}
          onview={(view) => visit(`/${view}`)}
          onvisit={visit}
          onexplain={canAnalyze ? explain : undefined}
          onrefresh={refreshAll}
          {onexpired}
        />
      </FeatureBoundary>
    {:else if (route === "packets" && !canObserve) || (route === "fleet" && (!active || (!canObserve && !(ownerPage && isAdmin))))}
      {@render needsMap()}
    {:else if route === "packets"}
      <LazyFeature
        id="core.packets"
        load={loadPackets}
        title={page.title}
        heading
      >
        {#snippet children({ default: LatestPackets })}<LatestPackets
            view={packets}
            {mesh}
            title={page.title}
            {frozen}
            onnavigate={navigate}
            onrefresh={refreshAll}
          />{/snippet}
      </LazyFeature>
    {:else if route === "fleet"}
      <LazyFeature load={loadFleet} title={page.title} heading>
        {#snippet children({ default: Fleet })}<Fleet
            subpath={childId(path, "fleet")}
            canAdd={isAdmin}
            {canObserve}
            canCommand={permissions.includes("radio:command")}
            held={historicalFleet}
            {permissionRevision}
            onvisit={visit}
            onnavigate={navigate}
          />{/snippet}
      </LazyFeature>
    {:else if route === "settings"}
      <LazyFeature
        id="core.settings"
        load={loadSettings}
        title={page.title}
        heading
      >
        {#snippet children({ default: Settings })}<Settings
            rows={settingsRows}
            advanced={advancedRows}
            bind:open={advancedOpen}
            onnavigate={navigate}
          />{/snippet}
      </LazyFeature>
    {:else if route === "messages"}
      <LazyFeature
        id="core.messages"
        load={loadMessages}
        title={page.title}
        heading
      >
        {#snippet children({ default: Messages })}<Messages
            conversationId={childId(path, "messages")}
            {snapshot}
            {messageRevision}
            {permissions}
            session={messageSession}
            onunread={(total) => (unreadMessages = total)}
            onnavigate={navigate}
            onvisit={visit}
            onrecheck={refreshAll}
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else if route === "analysis" || route === "facts" || route === "analysis-settings" || route === "new-place"}
      <LazyFeature
        id="core.analysis"
        load={loadAnalysis}
        title={page.title}
        heading
      >
        {#snippet children({ default: AnalysisRoute })}<AnalysisRoute
            page={route as
              "analysis" | "facts" | "analysis-settings" | "new-place"}
            title={page.title}
            threadId={route === "analysis" ? childId(path, "analysis") : null}
            bind:session={analysis}
            {permissions}
            {snapshot}
            source={mesh.source}
            onnavigate={navigate}
            onvisit={visit}
            onselect={selectOnMap}
            onrule={draftRule}
            onrecheck={refreshAll}
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else if route === "rules" || route === "rule" || route.startsWith("rule-")}
      <LazyFeature id="core.rules" load={loadRules} title={page.title} heading>
        {#snippet children({ default: Rules })}<Rules
            {path}
            route={route as RuleRoute}
            title={page.title}
            bind:ruleName
            ruleId={path.split("/")[2] || null}
            {snapshot}
            {permissions}
            bind:drafts={ruleDrafts}
            bind:suggestion={ruleSuggestion}
            onnavigate={navigate}
            onvisit={visit}
            onrecheck={refreshAll}
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else if route === "connect" && !isAdmin}
      {@render denied("Only an administrator can add a connection.")}
    {:else if route === "sources" || route === "connect"}
      <LazyFeature
        id="core.connections"
        load={loadConnections}
        title={page.title}
        heading
      >
        {#snippet children({ default: ConnectionsRoute })}<ConnectionsRoute
            step={route === "connect" ? (childId(path, "connect") ?? "") : null}
            {snapshot}
            canManage={isAdmin}
            offerDevices={isAdmin && webName?.step === "new" && isLocal}
            onnavigate={navigate}
            onvisit={visit}
          />{/snippet}
      </LazyFeature>
    {:else if route === "source" || page.path.startsWith(PAGES["source-settings"].path)}
      <LazyFeature
        id="core.sources"
        load={loadSources}
        title={page.title}
        heading
      >
        {#snippet children({ default: Sources })}<Sources
            page={childId(path, "source-settings")}
            {snapshot}
            {permissions}
            {permissionRevision}
            onnavigate={navigate}
            onvisit={visit}
            onpermissiondenied={() => onidentity(false)}
            {onrefresh}
            onrecheck={refreshAll}
          />{/snippet}
      </LazyFeature>
    {:else if inPhone}
      <LazyFeature id="core.phone" load={loadPhone} title={page.title} heading>
        {#snippet children({ default: PhoneApp })}<PhoneApp
            page={path.slice(PAGES.phone.path.length + 1)}
            {webName}
            title={page.title}
            {snapshot}
            {permissions}
            {permissionRevision}
            onnavigate={navigate}
            onvisit={visit}
            onpermissiondenied={() => onidentity(false)}
            onrecheck={refreshAll}
          />{/snippet}
      </LazyFeature>
    {:else if route === "alerts" || route === "new-alert"}
      <LazyFeature
        id="core.alerts"
        load={loadAlerts}
        title={page.title}
        heading
      >
        {#snippet children({ default: Alerts })}<Alerts
            {attention}
            adding={route === "new-alert"}
            {snapshot}
            {canObserve}
            canManage={permissions.includes("rules:manage")}
            onnavigate={navigate}
            onvisit={visit}
            onselect={selectOnMap}
            onrecheck={refreshAll}
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else if route === "saved-messages"}
      {#if permissions.includes("messages:read")}
        <LazyFeature
          id="core.settings.messages"
          load={loadSavedMessages}
          title={page.title}
          heading
        >
          {#snippet children({ default: SavedMessages })}<SavedMessages
              {onexpired}
            />{/snippet}
        </LazyFeature>
      {:else}{@render denied(
          "This page needs an account that can read messages.",
        )}{/if}
    {:else if route === "appearance"}
      <LazyFeature
        id="core.appearance"
        load={loadAppearance}
        title={page.title}
        heading
      >
        {#snippet children({ default: Appearance })}<Appearance
            bind:basemap
          />{/snippet}
      </LazyFeature>
    {:else if route === "account" || route === "password" || route === "browsers"}
      <LazyFeature
        id="core.account"
        load={loadAccount}
        title={page.title}
        heading
      >
        {#snippet children({ default: Account })}<Account
            page={route as "account" | "password" | "browsers"}
            username={owner.username}
            {isAdmin}
            {signingOut}
            {onsignout}
            onnavigate={navigate}
            onrecheck={refreshAll}
          />{/snippet}
      </LazyFeature>
    {:else if (route === "access" || route === "new-key" || route === "devices" || route === "updates") && !isAdmin}
      {@render denied("Only an administrator can see this page.")}
    {:else if route === "access" || route === "new-key"}
      <LazyFeature
        id="core.settings.access"
        load={loadAccess}
        title={page.title}
        heading
      >
        {#snippet children({ default: Access })}<Access
            notice={accessNotice}
            making={route === "new-key"}
            onnavigate={navigate}
            onvisit={visit}
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else if route === "devices" || route === "updates"}
      <LazyFeature
        id="core.settings.installation"
        load={loadInstallation}
        title={page.title}
        heading
      >
        {#snippet children({ Devices, Updates })}
          {#if route === "devices"}<Devices bind:webName />
          {:else}<Updates bind:updates />{/if}
        {/snippet}
      </LazyFeature>
    {:else if route === "storage"}
      {#if canOpenStorage}
        <LazyFeature
          id="core.settings.storage"
          load={loadStorage}
          title={page.title}
          heading
        >
          {#snippet children({ default: Storage })}<Storage
              {permissions}
              {permissionRevision}
              onrecheck={refreshAll}
              {onexpired}
            />{/snippet}
        </LazyFeature>
      {:else}{@render denied(
          "This page needs an administrator, or an account that can see radios and the map.",
        )}{/if}
    {:else if route === "plugins" && !canObserve}
      {@render needsMap()}
    {:else if route === "plugins"}
      <LazyFeature
        id="core.settings.plugins"
        load={loadPlugins}
        title={page.title}
        heading
      >
        {#snippet children({ default: Plugins })}<Plugins
            {onexpired}
          />{/snippet}
      </LazyFeature>
    {:else}
      <div class="page-column">
        <h1 id="page-heading" tabindex="-1">Page not found</h1>
        <p>BunnyUI has no page at this address.</p>
      </div>
    {/if}
  </Panel>
  <div class="app-map">
    {#if canObserve && active && (packets.on || ruleRequests || route === "packets")}
      {#await loadPacketFeed() then { default: PacketFeed }}
        <PacketFeed
          view={packets}
          {snapshot}
          paused={mesh.paused}
          {onexpired}
        />
      {:catch}
        <!-- The page with the latest packets says it. -->
      {/await}
    {/if}
    <MeshMap
      {mesh}
      {packets}
      {ruleRequests}
      drawing={route === "topology" ? "topology" : "map"}
      still={route === "connect"}
      {basemap}
      compactTools={!minimized &&
        (tall || (selectionOpen && mesh.selection?.kind !== "packet"))}
      choosing={isWorkspaceView(route)}
      onselect={pick}
      onempty={clearSelection}
      onplace={put}
      onpackets={() => visit("/packets")}
    />
  </div>
</div>

<ConfirmDialog
  open={active && pressed !== null}
  title="Leave this page?"
  description="What you have not saved here is lost."
  action={pressed?.action ?? "Open the radio"}
  onconfirm={leaveForMap}
  oncancel={() => {
    pressed = null;
  }}
/>
