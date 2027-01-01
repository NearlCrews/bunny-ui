<script lang="ts">
  import { onMount, type Snippet, tick, untrack } from "svelte";
  import { MediaQuery } from "svelte/reactivity";
  import { withRetry } from "../shared/with-retry";
  import { onThemeChange } from "../shared/theme";
  import Button from "../ui/Button.svelte";
  import Icon from "../ui/Icon.svelte";
  import type {
    Grouping,
    MapOverlay,
    Place,
    Placing,
    Point,
    Renderer,
    RendererCallbacks,
    RenderMode,
    RenderState,
    Scene,
    SceneNode,
  } from "./contracts";
  import GroupControl from "./GroupControl.svelte";
  import { GROUP_MIN_PX, readGrouping, storeGrouping } from "./grouping";
  import {
    BACKGROUND_FAILED,
    BACKGROUND_SHOWN,
    NO_BACKGROUND,
    NOT_STARTED,
    stopped,
  } from "./messages";
  import { controlsUsable, initialState } from "./progress";
  import { SMALL_MESH } from "./scene";
  import TrafficControl from "./TrafficControl.svelte";
  import {
    readTrafficVisibility,
    storeTrafficVisibility,
    type TrafficVisibility,
  } from "./traffic-visibility";

  let {
    scene,
    mode,
    onselect,
    onlinkselect,
    onempty,
    basemap = null,
    contextKey = "",
    compactTools = false,
    paused = false,
    onpause,
    packets = false,
    onpackets,
    onshowall,
    placing = null,
    placeOnClick = false,
    onplace,
    overlay,
    empty,
  }: {
    scene: Scene;
    mode: RenderMode;
    onselect: (id: string) => void;
    onlinkselect?: (id: string) => void;
    onempty?: () => void;
    basemap?: string | null;
    contextKey?: string;
    compactTools?: boolean;
    /** The picture does not follow new observations. */
    paused?: boolean;
    onpause?: () => void;
    /** Packets move over the map. */
    packets?: boolean;
    onpackets?: () => void;
    /** Null lets the size of the mesh decide which lines are shown. */
    onshowall?: (value: boolean | null) => void;
    /** A radio that the person can put where they press. */
    placing?: Placing | null;
    placeOnClick?: boolean;
    onplace?: (id: string, place: Place) => void;
    /** Drawn above the map and below its buttons. */
    overlay?: Snippet<[MapOverlay, TrafficVisibility]>;
    /** Stands in the place of a graph that has no line to draw. */
    empty?: Snippet;
  } = $props();
  const id = $props.id();
  const PANS = [
    ["left", -1, 0],
    ["up", 0, -1],
    ["down", 0, 1],
    ["right", 1, 0],
  ] as const;
  let stage: HTMLDivElement;
  let container: HTMLDivElement;
  let clear: HTMLDivElement;
  let dialog: HTMLDialogElement;
  let renderer = $state.raw<Renderer | null>(null);
  let renderState = $state<RenderState>({ ...initialState });
  let announcement = $state("");
  let attempt = $state(0);
  let chooser = $state<SceneNode[]>([]);
  let search = $state("");
  let chosenPixels = $state(readGrouping());
  let grouping = $state.raw<Grouping | null>(null);
  type OpenControl = "group" | "legend" | "pan";
  let openControl = $state<OpenControl | null>(null);
  let traffic = $state<TrafficVisibility>(readTrafficVisibility());
  let choices = $state.raw<Point | null>(null);
  let MapChoices = $state.raw<typeof import("./MapChoices.svelte").default>();
  /** The press that closes the choices must not open them again. */
  let choicesWereOpen = false;
  let lastSelected: string | null | undefined = undefined;
  let lastContextKey: string | undefined = undefined;
  let pendingAction: "" | "retry-visualization" | "retry-basemap" = "";
  const phone = new MediaQuery("(max-width: 47.999rem)");
  const what = $derived(mode === "map" ? "map" : "graph");
  const effectiveScene = $derived(
    mode === "map" ? { ...scene, trafficVisibility: traffic } : scene,
  );
  /** A small mesh shows every radio, and joins only markers that touch. */
  const small = $derived(scene.nodes.length <= SMALL_MESH);
  const groupPixels = $derived(small ? GROUP_MIN_PX : chosenPixels);
  const controlsEnabled = $derived(
    renderer !== null && controlsUsable(renderState),
  );
  /** The graph has nothing to move or to zoom. */
  const blank = $derived(
    mode === "topology" &&
      renderState.phase !== "failed" &&
      renderState.renderedRevision > 0 &&
      renderState.visibleNodeCount === 0,
  );
  const basemapFailed = $derived(
    mode === "map" &&
      Boolean(basemap) &&
      renderState.phase === "ready" &&
      renderState.message.startsWith(BACKGROUND_FAILED),
  );
  const matches = $derived(
    chooser.filter((node) =>
      `${node.name} ${node.id} ${node.protocol}`
        .toLowerCase()
        .includes(search.toLowerCase()),
    ),
  );

  $effect(() => {
    const view = mode;
    const style = basemap;
    const retry = attempt;
    if (!container) return;
    const initial = untrack(() => effectiveScene);
    lastSelected = initial.selected;
    lastContextKey = untrack(() => contextKey);
    let disposed = false;
    let instance: Renderer | null = null;
    let announcedBasemapFallback = false;
    let announcedFailure = "";
    renderState = { ...initialState };
    chooser = [];
    choices = null;
    openControl = null;
    if (!pendingAction) announcement = "";
    const callbacks: RendererCallbacks = {
      report: (next) => {
        if (disposed) return;
        renderState = next;
        if (next.phase === "failed") {
          pendingAction = "";
          if (next.message !== announcedFailure) {
            announcedFailure = next.message;
            announcement = next.message;
          }
          return;
        }
        if (next.phase === "ready") {
          announcedFailure = "";
          const basemapUnavailable =
            view === "map" &&
            Boolean(style) &&
            next.message.startsWith(BACKGROUND_FAILED);
          if (basemapUnavailable) {
            if (
              !announcedBasemapFallback ||
              pendingAction === "retry-basemap"
            ) {
              announcedBasemapFallback = true;
              announcement = `${BACKGROUND_FAILED} ${NO_BACKGROUND}`;
            }
            pendingAction = "";
          } else if (pendingAction === "retry-basemap") {
            announcedBasemapFallback = false;
            announcement = BACKGROUND_SHOWN;
            pendingAction = "";
          } else if (pendingAction === "retry-visualization") {
            announcement = `The ${view === "map" ? "map" : "graph"} is ready.`;
            pendingAction = "";
          }
        }
      },
      select: (node) => {
        if (!disposed) onselect(node);
      },
      selectLink: (linkId) => {
        if (!disposed) onlinkselect?.(linkId);
      },
      open: (point) => {
        if (!disposed) openChoices(point);
      },
      empty: (point) => {
        if (disposed) return;
        if (choicesWereOpen || choices) {
          choicesWereOpen = false;
          choices = null;
        } else if (placeOnClick && placing && renderer?.locate)
          openChoices(point);
        else onempty?.();
      },
      grouped: (next) => {
        if (!disposed) grouping = next;
      },
      choose: (nodes) => {
        if (!disposed) {
          search = "";
          chooser = nodes;
          lastSelected = untrack(() => scene.selected);
          lastContextKey = untrack(() => contextKey);
          announcement = `${nodes.length} radios are near here. Choose one.`;
        }
      },
    };
    async function start(): Promise<void> {
      try {
        if (view === "map") {
          const { createMap } = await withRetry(() => import("./map"));
          if (disposed) return;
          instance = createMap(
            container,
            initial,
            callbacks,
            style,
            untrack(() => groupPixels),
          );
        } else {
          const { createTopology } = await withRetry(
            () => import("./topology"),
          );
          if (disposed) return;
          instance = createTopology(container, initial, callbacks);
        }
        if (disposed) {
          instance.dispose();
          return;
        }
        renderer = instance;
      } catch {
        if (!disposed) {
          pendingAction = "";
          const message = `The ${what} did not start. ${NOT_STARTED}`;
          renderState = {
            ...initialState,
            phase: "failed",
            message,
          };
          announcement = message;
        }
      }
    }
    void retry;
    void start();
    return () => {
      disposed = true;
      instance?.dispose();
      if (renderer === instance) renderer = null;
    };
  });
  $effect(() => {
    if (!renderer) return;
    const nextScene = effectiveScene;
    const nextContext = contextKey;
    const currentChooser = untrack(() => chooser);
    if (currentChooser.length) {
      if (
        (lastSelected !== undefined && nextScene.selected !== lastSelected) ||
        (lastContextKey !== undefined && nextContext !== lastContextKey)
      ) {
        chooser = [];
      } else {
        const nodesById: Record<string, SceneNode> = Object.create(null);
        for (const node of nextScene.nodes) nodesById[node.id] = node;
        chooser = currentChooser.flatMap((node) => {
          const updated = nodesById[node.id];
          return updated ? [updated] : [];
        });
      }
    }
    lastSelected = nextScene.selected;
    lastContextKey = nextContext;
    try {
      renderer.update(nextScene);
    } catch {
      chooser = [];
      renderer.dispose();
      renderer = null;
      const message = stopped(what);
      renderState = {
        ...untrack(() => renderState),
        phase: "failed",
        webgl2: false,
        message,
      };
      announcement = message;
    }
  });
  $effect(() => {
    renderer?.group?.(groupPixels);
  });
  // The statement and the buttons replace each other, and one can have the focus.
  $effect.pre(() => {
    void blank;
    if (!stage?.contains(document.activeElement)) return;
    void tick().then(() => {
      if (document.activeElement === document.body)
        stage
          ?.querySelector<HTMLElement>(
            ".renderer-tools-menu:not([open]) > summary, .renderer-controls > button:not(:disabled)",
          )
          ?.focus();
    });
  });
  $effect(() => {
    if (!dialog) return;
    if (chooser.length && !dialog.open) dialog.showModal();
    else if (!chooser.length && dialog.open) dialog.close();
  });
  // The panel covers a part of the map. The styles know which part stays clear.
  $effect(() => {
    const target = renderer;
    if (!stage || !clear || !container) return;
    const panel = stage
      .closest(".app-shell")
      ?.querySelector<HTMLElement>(".app-panel");
    const surface = stage.parentElement;
    const measure = (): void => {
      if (panel && surface) {
        if (phone.current) {
          const sheet = panel.getBoundingClientRect();
          const viewport = stage.getBoundingClientRect();
          const covered = sheet.height
            ? Math.min(
                viewport.height,
                Math.max(0, viewport.bottom - sheet.top),
              )
            : 0;
          surface.style.setProperty("--sheet-cover", `${covered}px`);
          surface.inert = covered > 0 && viewport.height - covered < 44;
        } else {
          surface.style.removeProperty("--sheet-cover");
          surface.inert = false;
        }
      }
      if (!target?.cover) return;
      const all = container.getBoundingClientRect();
      const part = clear.getBoundingClientRect();
      if (!part.width || !part.height) return;
      target.cover?.({
        top: Math.max(0, part.top - all.top),
        right: Math.max(0, all.right - part.right),
        bottom: Math.max(0, all.bottom - part.bottom),
        left: Math.max(0, part.left - all.left),
      });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(clear);
    observer.observe(stage);
    if (panel) observer.observe(panel);
    return () => {
      observer.disconnect();
      if (surface) {
        surface.style.removeProperty("--sheet-cover");
        surface.inert = false;
      }
    };
  });
  function setGrouping(pixels: number): void {
    chosenPixels = pixels;
    storeGrouping(pixels);
  }

  function setTraffic(next: TrafficVisibility): void {
    traffic = next;
    storeTrafficVisibility(next);
  }

  /** One popover at a time, because they share a place. */
  const isOpen = (control: OpenControl): boolean => openControl === control;
  function setOpen(control: OpenControl, next: boolean): void {
    if (next) openControl = control;
    else if (openControl === control) openControl = null;
  }

  function openChoices(point: Point): void {
    choicesWereOpen = false;
    choices = point;
    if (!MapChoices)
      void withRetry(() => import("./MapChoices.svelte")).then(
        (module) => (MapChoices = module.default),
        () => {
          // A later press has its own try.
          if (choices !== point) return;
          choices = null;
          announcement = "Map choices unavailable.";
        },
      );
  }

  function showAll(): void {
    renderer?.reset();
    announcement = `The ${what} shows all radios.`;
  }

  onMount(() => {
    const colors = matchMedia("(forced-colors: active)");
    const recolor = (): void => renderer?.recolor();
    const stopTheme = onThemeChange(recolor);
    colors.addEventListener("change", recolor);
    return () => {
      stopTheme();
      colors.removeEventListener("change", recolor);
    };
  });
</script>

{#snippet controls()}
  <div
    class="renderer-controls"
    role="group"
    aria-label={`Controls of the ${what}`}
    data-floating-boundary
  >
    {#if mode === "map"}
      {#if !small}<GroupControl
          bind:open={() => isOpen("group"), (next) => setOpen("group", next)}
          pixels={chosenPixels}
          {grouping}
          onchange={setGrouping}
        />{/if}
    {:else if !blank}
      <details
        data-floating-layer
        bind:open={() => isOpen("pan"), (next) => setOpen("pan", next)}
      >
        <summary aria-label={`Move the ${what}`} data-tip={`Move the ${what}`}>
          <Icon name="move" />
        </summary>
        <div class="renderer-pan">
          {#each PANS as [name, horizontal, vertical] (name)}<Button
              onclick={() => renderer?.pan(horizontal, vertical)}
              disabled={!controlsEnabled}
              aria-label={`Pan ${what} ${name}`}
            >
              <Icon {name} />
            </Button>{/each}
          <Button onclick={showAll} disabled={!controlsEnabled}>
            Show all
          </Button>
        </div>
      </details>
    {/if}
    {#if !blank}<Button
        onclick={() => renderer?.zoom(1)}
        disabled={!controlsEnabled}
        aria-label={`Zoom in ${what}`}
        data-tip={`Zoom in ${what}`}
      >
        <Icon name="plus" />
      </Button>
      <Button
        onclick={() => renderer?.zoom(-1)}
        disabled={!controlsEnabled}
        aria-label={`Zoom out ${what}`}
        data-tip={`Zoom out ${what}`}
      >
        <Icon name="minus" />
      </Button>{/if}
    {#if !blank}<TrafficControl
        bind:open={() => isOpen("legend"), (next) => setOpen("legend", next)}
        {mode}
        scene={effectiveScene}
        drawing={renderState}
        {traffic}
        ontraffic={setTraffic}
        onown={mode === "map" &&
        scene.nodes.some((node) => node.own && node.position)
          ? () => {
              renderer?.frameOwn?.();
              announcement = "The map shows your radios.";
            }
          : undefined}
        {onshowall}
        onannounce={(text) => (announcement = text)}
      />{/if}
    {#if onpackets && mode === "map"}<Button
        onclick={onpackets}
        aria-label="Show packets"
        aria-pressed={packets}
        data-tip="Show packets"
      >
        <Icon name="packets" />
      </Button>{/if}
    {#if onpause}<Button
        onclick={onpause}
        aria-label={paused ? "Resume live updates" : "Pause live updates"}
        data-tip={paused ? "Resume live updates" : "Pause live updates"}
      >
        <Icon name={paused ? "play" : "pause"} />
      </Button>{/if}
  </div>
{/snippet}

<section
  class="renderer-surface"
  aria-label={mode === "map" ? "Map" : "Graph"}
  data-testid="renderer-surface"
  data-renderer={mode}
  data-ready={renderState.phase === "ready"}
  data-phase={renderState.phase}
  data-webgl2={renderState.webgl2}
  data-node-count={scene.nodes.length}
  data-link-count={scene.links.length}
  data-rendered-revision={renderState.renderedRevision}
  data-visible-link-count={renderState.visibleLinkCount}
  data-visible-node-count={renderState.visibleNodeCount}
  data-rendered-evidence-patterns={renderState.renderedEvidencePatterns?.join(
    ",",
  ) ?? ""}
>
  <div class="renderer-stage" bind:this={stage}>
    <!-- svelte-ignore a11y_no_static_element_interactions (this only notes a press, and the canvas inside handles the keys) -->
    <div
      class="renderer-canvas"
      bind:this={container}
      onpointerdowncapture={(event) =>
        (choicesWereOpen = event.button === 0 && choices !== null)}
    ></div>
    <div class="renderer-clear" bind:this={clear} aria-hidden="true">
      {#if openControl === "group" && grouping && !small}<div
          class="renderer-ring"
          style:inline-size={`${2 * grouping.pixels}px`}
        ></div>{/if}
    </div>
    <div class="renderer-notifications">
      {#if overlay && renderer?.overlay && renderState.phase !== "failed"}
        {@render overlay(renderer.overlay, traffic)}
      {/if}
      {#if basemapFailed}
        <div class="renderer-notice" data-testid="basemap-notice">
          <span>{BACKGROUND_FAILED}</span>
          <Button
            onclick={() => {
              pendingAction = "retry-basemap";
              announcement = "Loading the map background again.";
              attempt += 1;
            }}
          >
            Load it again
          </Button>
        </div>
      {/if}
    </div>
    {#if blank && empty}<div class="renderer-empty">{@render empty()}</div>{/if}
    {#if choices && MapChoices}
      <MapChoices
        point={choices}
        placing={renderer?.locate ? placing : null}
        onplace={(point) => {
          const place = renderer?.locate?.(point);
          if (place && placing) onplace?.(placing.id, place);
        }}
        oncenter={(point) => {
          renderer?.center?.(point);
          announcement = "The map moved.";
        }}
        onall={showAll}
        onclose={() => (choices = null)}
      />
    {/if}
    {#if compactTools && phone.current}
      <details
        class="renderer-tools-menu"
        data-floating-layer
        data-floating-boundary
      >
        <summary aria-label={`${mode === "map" ? "Map" : "Graph"} tools`}>
          Tools
        </summary>
        {@render controls()}
      </details>
    {:else}
      {@render controls()}
    {/if}
    {#if renderState.phase === "failed"}<div class="renderer-failure">
        <h2>The {what} is not shown</h2>
        <p>{renderState.message}</p>
        <Button
          onclick={() => {
            pendingAction = "retry-visualization";
            announcement = "Starting again.";
            attempt += 1;
          }}
        >
          Try again
        </Button>
      </div>{/if}
  </div>
  <p class="sr-only" data-testid="renderer-status">
    {renderState.message}
  </p>
  <p
    class="sr-only"
    role="status"
    aria-live="polite"
    aria-atomic="true"
    data-testid="renderer-announcement"
  >
    {announcement}
  </p>
</section>

<dialog
  bind:this={dialog}
  aria-labelledby={`${id}-chooser-heading`}
  onclose={() => {
    chooser = [];
  }}
>
  <h2 id={`${id}-chooser-heading`}>Which radio?</h2>
  <p>{chooser.length} radios are near here.</p>
  <div class="ui-field">
    <label for={`${id}-chooser-search`}>Find a radio</label>
    <input id={`${id}-chooser-search`} type="search" bind:value={search} />
  </div>
  <ul class="renderer-chooser">
    {#each matches.slice(0, 100) as node (node.id)}<li>
        <button
          type="button"
          onclick={() => {
            onselect(node.id);
            chooser = [];
          }}
        >
          <strong><bdi>{node.name}</bdi></strong>
          <span>
            {node.protocol === "meshtastic" ? "Meshtastic" : "MeshCore"}
          </span>
          <code><bdi>{node.id}</bdi></code>
        </button>
      </li>{/each}
  </ul>
  {#if !matches.length}<p>No radio has this name or ID.</p>{/if}
  {#if matches.length > 100}<p>
      Showing the first 100 of {matches.length}. Type more of the name to find
      the others.
    </p>{/if}
  <Button
    onclick={() => {
      chooser = [];
    }}
  >
    Close
  </Button>
</dialog>
