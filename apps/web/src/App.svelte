<script lang="ts">
  import { onMount, tick } from "svelte";
  const loadAuth = () => import("./features/auth/AuthGate.svelte");
  const loadExpiredSession = () =>
    import("./features/auth/ExpiredSession.svelte");
  import { connectMeshStream, type MeshStream } from "./live/client";
  import { sessionNotices } from "./live/session-notices";
  import Shell from "./Shell.svelte";
  import {
    api,
    errorMessage,
    isUnauthorized,
    onPermissionDenied,
    onUnauthorized,
  } from "./shared/api";
  import { elementById, restoreLostFocus } from "./shared/focus";
  import { notifyRefreshRequested } from "./shared/pending-refresh";
  import { withRetry } from "./shared/with-retry";
  import type { Identity, Snapshot, StreamMessage } from "./shared/types";
  import Button from "./ui/Button.svelte";
  import LazyFeature from "./ui/LazyFeature.svelte";
  import { fitKeyboardViewport } from "./ui/keyboard-viewport";
  import { manageFloatingLayers } from "./ui/floating-layers";

  const loadCatalog = () => import("./CatalogPage.svelte");
  /** The catalog has its own window, and needs no session. */
  const catalog = location.pathname === "/catalog";

  let phase = $state<"checking" | "setup" | "signin" | "signedin" | "failed">(
    "checking",
  );
  let owner = $state<Identity | null>(null);
  let snapshot = $state<Snapshot | null>(null);
  let streamState = $state("connecting");
  /** Stays true during a new attempt, so the notice does not blink. */
  let streamStopped = $state(false);
  let streamDetail = $state("Loading the first data.");
  let shellError = $state("");
  let signingOut = $state(false);
  let permissionRevision = $state(0);
  let messageRevision = $state(0);
  const healthRefreshMs = 30_000;
  let disposed = false;
  let authGeneration = 0;
  let stream: MeshStream | null = null;
  let identityController: AbortController | null = null;
  let identityRefresh: Promise<void> | null = null;
  let pendingIdentityRestore = false;

  const isHttp = location.protocol === "http:";
  function cancelIdentityRefresh(): void {
    identityController?.abort();
    identityController = null;
    identityRefresh = null;
    pendingIdentityRestore = false;
  }

  function clearSession(): void {
    cancelIdentityRefresh();
    authGeneration += 1;
    phase = "signin";
    forget();
  }

  /** The shell holds what a person typed or chose, and goes with its owner. */
  function forget(): void {
    owner = null;
    snapshot = null;
    if (location.search) history.replaceState(null, "", location.pathname);
  }

  async function initialize(): Promise<void> {
    cancelIdentityRefresh();
    const generation = ++authGeneration;
    phase = "checking";
    shellError = "";
    try {
      const status = await withRetry(api.setupStatus);
      if (disposed || generation !== authGeneration) return;
      if (!status.claimed) {
        phase = "setup";
        return;
      }
      const identity = await withRetry(() => api.me());
      if (!disposed && generation === authGeneration) authenticated(identity);
    } catch (error) {
      if (disposed || generation !== authGeneration) return;
      if (isUnauthorized(error)) phase = "signin";
      else {
        phase = "failed";
        shellError = errorMessage(error);
      }
    }
  }

  function authenticated(identity: Identity): void {
    const resuming =
      owner?.username === identity.username && phase !== "signedin";
    cancelIdentityRefresh();
    authGeneration += 1;
    permissionRevision += 1;
    if (owner && identity.username !== owner.username) forget();
    owner = identity;
    phase = "signedin";
    shellError = "";
    if (resuming) {
      const generation = authGeneration;
      void tick().then(() => {
        if (!disposed && phase === "signedin" && generation === authGeneration)
          notifyRefreshRequested("authentication");
      });
    }
  }

  function expire(notifyStream = true): void {
    if (signingOut || phase !== "signedin") return;
    cancelIdentityRefresh();
    authGeneration += 1;
    phase = "signin";
    if (notifyStream) stream?.logout("expired");
  }

  function refreshIdentity(allowRestore = false): void {
    if (disposed || phase !== "signedin" || !owner) return;
    // Only checks with the same restore eligibility share a request. A denial must
    // not reuse an older confirmation, and an explicit confirmation must not reuse
    // a response that may predate a denial.
    if (identityRefresh && allowRestore !== pendingIdentityRestore)
      cancelIdentityRefresh();
    if (identityRefresh) return;
    const generation = authGeneration;
    const controller = new AbortController();
    identityController = controller;
    pendingIdentityRestore = allowRestore;
    identityRefresh = (async () => {
      try {
        const identity = await api.me(controller.signal);
        if (
          disposed ||
          controller.signal.aborted ||
          generation !== authGeneration ||
          phase !== "signedin"
        )
          return;
        if (owner && identity.username !== owner.username) forget();
        owner = identity;
        if (pendingIdentityRestore) permissionRevision += 1;
      } catch (error) {
        if (
          disposed ||
          controller.signal.aborted ||
          generation !== authGeneration
        )
          return;
        if (isUnauthorized(error)) expire(true);
      } finally {
        if (identityController === controller) {
          identityController = null;
          identityRefresh = null;
          pendingIdentityRestore = false;
        }
      }
    })();
  }

  function receive(message: StreamMessage): void {
    if (message.type === "snapshot") snapshot = message.snapshot;
    else if (message.type === "messages-changed") messageRevision += 1;
    else if (message.type === "state") {
      streamState = message.state;
      if (message.state !== "connecting")
        streamStopped = message.state !== "connected";
      streamDetail = message.detail;
    } else if (message.reason === "logout") {
      clearSession();
    } else expire(false);
  }

  $effect(() => {
    if (phase !== "signedin" || !owner) return;
    const connection = connectMeshStream(receive);
    stream = connection;
    const interval = setInterval(() => {
      if (document.visibilityState === "hidden") return;
      connection.refresh("background");
    }, healthRefreshMs);
    const onVisibility = (): void => {
      if (document.visibilityState === "visible") connection.refresh();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibility);
      connection.close();
      if (stream === connection) stream = null;
    };
  });

  async function logout(): Promise<void> {
    if (signingOut) return;
    signingOut = true;
    try {
      await api.logout();
      stream?.logout("logout");
      clearSession();
    } catch (error) {
      if (isUnauthorized(error)) {
        stream?.logout("logout");
        clearSession();
      } else shellError = errorMessage(error);
    } finally {
      signingOut = false;
    }
  }

  onMount(manageFloatingLayers);
  onMount(fitKeyboardViewport);
  onMount(() => {
    const sessionChannel = sessionNotices((reason) => {
      if (reason === "logout") clearSession();
    });
    if (!catalog) void initialize();
    const stopUnauthorized = onUnauthorized(() => expire(true));
    const stopPermissionDenied = onPermissionDenied(() => {
      refreshIdentity(false);
    });
    return () => {
      disposed = true;
      cancelIdentityRefresh();
      authGeneration += 1;
      stopUnauthorized();
      stopPermissionDenied();
      sessionChannel?.close();
      stream?.close();
    };
  });

  /** What the page is about before a person is signed in. */
  const title = $derived(
    catalog
      ? "Component catalog"
      : {
          checking: "",
          setup: "Set up BunnyUI",
          signin: "Sign in",
          signedin: "",
          failed: "Could not connect",
        }[phase],
  );
</script>

<svelte:head>
  {#if !owner}<title>{title ? `${title} · BunnyUI` : "BunnyUI"}</title>{/if}
  <meta name="description" content="A map of your radio mesh." />
</svelte:head>

{#if catalog}<LazyFeature
    id="core.catalog"
    load={loadCatalog}
    title="Component catalog"
    heading
  >
    {#snippet children({ default: CatalogPage })}<CatalogPage />{/snippet}
  </LazyFeature>
{:else if owner}
  {#key owner.username}
    <Shell
      {owner}
      active={phase === "signedin"}
      {snapshot}
      {streamState}
      {streamStopped}
      {streamDetail}
      {permissionRevision}
      {messageRevision}
      {signingOut}
      error={shellError}
      onsignout={() => void logout()}
      onrefresh={() => stream?.refresh()}
      onidentity={refreshIdentity}
      onexpired={() => expire(true)}
    />
  {/key}
  {#if phase === "signin"}<LazyFeature
      id="core.expired-session"
      load={loadExpiredSession}
      title="Sign in to continue"
    >
      {#snippet children({ default: ExpiredSession })}{#if owner}<ExpiredSession
            username={owner.username}
            onauthenticated={authenticated}
          />{/if}{/snippet}
    </LazyFeature>{/if}
{:else}
  <header class="app-header">
    <span class="brand">
      <img src="/assets/icon.svg" width="28" height="28" alt="" />
      <span>BunnyUI</span>
    </span>
  </header>
  {#if isHttp}<div class="transport-notice" role="note">
      This connection is not encrypted. Use an HTTPS address if you have one.
    </div>{/if}
  <main id="main" class="auth-main" tabindex="-1">
    {#if phase === "setup" || phase === "signin"}<LazyFeature
        load={loadAuth}
        {title}
      >
        {#snippet children({ default: AuthGate })}<AuthGate
            mode={phase === "setup" ? "setup" : "signin"}
            onauthenticated={authenticated}
          />{/snippet}
      </LazyFeature>{:else if phase === "failed"}<section class="auth-panel">
        <h1>BunnyUI could not connect</h1>
        <p class="field-error" role="status">{shellError}</p>
        <Button
          onclick={async () => {
            // The button is gone while BunnyUI tries, and may not return.
            await initialize();
            await tick();
            restoreLostFocus([elementById("main")]);
          }}
        >
          Try again
        </Button>
      </section>{:else}<section class="auth-panel">
        <h1>Opening BunnyUI</h1>
        <p role="status">One moment…</p>
      </section>{/if}
  </main>
{/if}
