<script lang="ts">
  import { onMount } from "svelte";
  import { directSourcesApi } from "../../shared/direct-sources-api";
  import { restoreFocusToHeading } from "../../shared/focus";
  import { type PollResult, startPolling } from "../../shared/poll";
  import { sourcesApi } from "../../shared/sources-api";
  import { PUBLIC_SERVER } from "./regions";
  import { ADD, BY_HAND, condition, heard } from "./words";

  const POLL_MS = 1500;
  /** How long a connection may take before the page says that it does not answer. */
  const PATIENCE_MS = {
    public: 30_000,
    server: 30_000,
    radio: 90_000,
    bluetooth: 300_000,
  };
  /** A first attempt can fail and recover by itself. */
  const LOST_MS = 15_000;

  let {
    sourceId,
    radios,
    offerDevices,
    onnavigate,
  }: {
    sourceId: string;
    radios: number;
    offerDevices: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  let name = $state("");
  /** Unset until the first answer says what this connection is. */
  let kind = $state<keyof typeof PATIENCE_MS | null>(null);
  let view = $state<
    "waiting" | "connected" | "late" | "other" | "off" | "missing"
  >("waiting");
  let offline = $state(false);
  const mqtt = $derived(kind === "public" || kind === "server");
  const settings = $derived(`${BY_HAND}/${sourceId}`);

  // The step changes by itself. Its heading stays the same element and keeps the
  // focus, so a status says the change once in every screen reader.
  const said = $derived(
    {
      waiting: "",
      connected: `${name} is connected.`,
      late: `${name} does not answer yet.`,
      other: `Another radio answered instead of ${name}.`,
      off: `${name} is turned off.`,
      missing: "This connection no longer exists.",
    }[view],
  );

  async function read(
    signal: AbortSignal,
  ): Promise<{ state?: string; code?: string | null } | null> {
    const [direct, internet] = await Promise.all([
      directSourcesApi.sources(signal),
      sourcesApi.sources(signal),
    ]);
    const radio = direct.find(({ id }) => id === sourceId);
    const server = internet.find(({ id }) => id === sourceId);
    const source = radio ?? server;
    if (!source) return null;
    name = source.settings.name;
    kind = server
      ? server.settings.hostname === PUBLIC_SERVER
        ? "public"
        : "server"
      : radio?.settings.transport === "ble"
        ? "bluetooth"
        : "radio";
    return source.settings.enabled
      ? { state: source.health?.state, code: source.health?.code }
      : { state: "disabled" };
  }

  onMount(() => {
    const controller = new AbortController();
    const began = performance.now();

    async function poll(): Promise<PollResult> {
      const before = view;
      try {
        const found = await read(controller.signal);
        offline = false;
        const waited = performance.now() - began;
        const now = condition(found?.state);
        if (!found) view = "missing";
        else if (now === "connected") view = "connected";
        else if (now === "off") view = "off";
        else if (found.code === "radio_identity_mismatch") view = "other";
        // The next attempt has no reason yet, so the last one stays.
        else if (
          now === "connecting"
            ? view !== "other" && waited > PATIENCE_MS[kind ?? "radio"]
            : waited > LOST_MS
        )
          view = "late";
      } catch {
        if (controller.signal.aborted) return "done";
        offline = true;
      }
      if (view !== before) await restoreFocusToHeading();
      if (!["waiting", "late", "other"].includes(view)) return "done";
      return offline ? "failed" : "again";
    }
    const stop = startPolling(poll, POLL_MS);
    return () => {
      controller.abort();
      stop();
    };
  });
</script>

{#snippet link(href: string, label: string, primary = false)}
  <a
    class={["ui-button", primary ? "button-primary" : "button-secondary"]}
    {href}
    onclick={(event) => onnavigate(event, href)}
  >
    {label}
  </a>
{/snippet}

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">
    {#if view === "connected"}<bdi>{name}</bdi> is connected
    {:else if view === "missing"}This connection no longer exists
    {:else if view === "late"}<bdi>{name}</bdi> does not answer yet
    {:else if view === "other"}Another radio answered
    {:else if view === "off"}<bdi>{name}</bdi> is turned off
    {:else if name}Connecting to <bdi>{name}</bdi>
    {:else}Connecting{/if}
  </h1>
  {#if view === "connected"}
    {#if mqtt}<p>
        Radios that report to this server now appear on your map too. BunnyUI
        only listens here.
      </p>{/if}
    <p>{heard(radios)}</p>
    <div class="actions">
      {#if offerDevices}{@render link(
          "/settings/devices",
          "Open it on your phone too (recommended)",
          true,
        )}{/if}
      {@render link("/map", "See my mesh", !offerDevices)}
    </div>
  {:else if view === "missing"}
    <p>Someone may have removed it.</p>
    <div class="actions">{@render link(ADD, "Add a connection", true)}</div>
  {:else if view === "off"}
    <p>BunnyUI is not listening here. You can turn it on in its settings.</p>
    <div class="actions">
      {@render link(settings, "Open its settings", true)}
      {@render link("/map", "See my mesh")}
    </div>
  {:else if view === "other"}
    <p>
      It is not <bdi>{name}</bdi>, so BunnyUI does not listen to it. The address
      may belong to another radio now.
    </p>
    <div class="actions">
      {@render link(ADD, "Look for my radio", true)}
      {@render link(settings, "Open its settings")}
    </div>
  {:else if view === "late"}
    <p>
      {kind === "public"
        ? "The server does not answer. Check that the BunnyUI computer has internet access. BunnyUI keeps trying."
        : kind === "server"
          ? "The server did not accept the connection. Check its name, port, username, and password."
          : "It is saved, and BunnyUI keeps trying. You can leave this page."}
    </p>
    <div class="actions">
      {#if kind === "public"}
        {@render link(`${ADD}/internet-${sourceId}`, "Change the area", true)}
      {:else if kind !== "server"}{@render link(
          "/map",
          "See my mesh",
          true,
        )}{/if}
      {@render link(settings, "Open its settings", kind === "server")}
    </div>
  {:else}
    <p role="status">
      {#if mqtt}
        This server passes on what radios report to it over MQTT. They appear on
        your map when it answers, usually within seconds.
      {:else if kind === "bluetooth"}
        BunnyUI asks your radio which other radios it knows. Over Bluetooth, the
        first time can take a few minutes.
      {:else if kind}
        BunnyUI asks your radio which other radios it knows. This takes a few
        seconds, or up to a minute when there are many.
      {/if}
    </p>
    {#if kind}
      <p>You do not have to wait here.</p>
      <div class="actions">{@render link("/map", "See my mesh")}</div>
    {/if}
  {/if}
  {#if offline}
    <p role="status">BunnyUI is not responding. This page keeps trying.</p>
  {/if}
  <p class="sr-only" role="status">{said}</p>
</div>
