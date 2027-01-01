<script lang="ts" module>
  export interface PanelLink {
    label: string;
    href: string;
    current?: boolean;
    badge?: string;
    badgeLabel?: string;
  }
</script>

<script lang="ts">
  import { type Snippet, tick } from "svelte";
  import Icon from "./Icon.svelte";

  let {
    places,
    alert = "",
    alertsHref,
    back = null,
    mark = "",
    wide = false,
    tall = $bindable(false),
    minimized = $bindable(false),
    onnavigate,
    onback,
    notice,
    children,
  }: {
    places: readonly PanelLink[];
    /** Open alerts or a failed alert read. Shown as a labeled indicator. */
    alert?: string;
    alertsHref: string;
    /** A page below a main place shows Back instead of the places. */
    back?: PanelLink | null;
    /** What waits behind the closed menu. */
    mark?: string;
    wide?: boolean;
    /** The sheet of a narrow window has its full height. */
    tall?: boolean;
    /** The entire panel is collapsed to a small corner button. */
    minimized?: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
    onback: (event: MouseEvent) => void;
    /** What fails now stands above everything else. */
    notice?: Snippet;
    children: Snippet;
  } = $props();

  /** A shorter movement is a press, not a drag. */
  const DRAG_PX = 24;
  let drag: { pointer: number; from: number } | null = null;
  let dragged = false;
  let editing = $state(false);
  let menuButton: HTMLButtonElement;
  const menuLabel = $derived(
    minimized ? `Show menu${mark && `, ${mark}`}` : "Hide menu",
  );

  async function toggleMenu(): Promise<void> {
    minimized = !minimized;
    await tick();
    menuButton?.focus({ preventScroll: true });
  }

  function startDrag(event: PointerEvent): void {
    if (event.button !== 0 || !(event.currentTarget instanceof HTMLElement))
      return;
    drag = { pointer: event.pointerId, from: event.clientY };
    dragged = false;
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function endDrag(event: PointerEvent): void {
    if (event.pointerId !== drag?.pointer) return;
    const distance = event.clientY - drag.from;
    drag = null;
    if (Math.abs(distance) < DRAG_PX) return;
    dragged = true;
    tall = distance < 0;
  }

  function toggle(): void {
    if (!dragged) tall = !tall;
    dragged = false;
  }
</script>

{#snippet menuButtonFor(open: boolean)}
  <button
    type="button"
    class={open ? "app-panel-toggle" : "app-panel-reopen"}
    bind:this={menuButton}
    aria-label={menuLabel}
    aria-controls="main"
    aria-expanded={open}
    data-tip={menuLabel}
    data-mark={(!open && mark) || undefined}
    onclick={toggleMenu}
  >
    <Icon name={open ? "left" : "menu"} />
  </button>
{/snippet}

<main
  id="main"
  class={[
    "app-panel",
    {
      "app-panel-wide": wide,
      "app-panel-tall": tall,
      "app-panel-minimized": minimized,
    },
  ]}
  tabindex="-1"
>
  <button
    type="button"
    class="app-panel-handle"
    aria-label={tall ? "Show more of the map" : "Show more of this panel"}
    onpointerdown={startDrag}
    onpointerup={endDrag}
    onpointercancel={() => (drag = null)}
    onclick={toggle}
  ></button>
  {@render notice?.()}
  {#if back}
    <a class="app-panel-back" href={back.href} onclick={onback}>{back.label}</a>
  {:else}
    <nav class="app-places" aria-label="Main">
      {#each places as place (place.label)}<a
          href={place.href}
          aria-current={place.current ? "page" : undefined}
          onclick={(event) => onnavigate(event, place.href)}
        >
          {#if place.badge}
            <span aria-hidden="true">{place.label}</span>
            <span class="app-place-badge" aria-hidden="true">
              {place.badge}
            </span>
            <span class="sr-only">
              {`${place.label}, ${place.badge}${place.badgeLabel ? ` ${place.badgeLabel}` : ""}`}
            </span>
          {:else}
            {place.label}
          {/if}
        </a>{/each}
    </nav>
  {/if}
  {#if !minimized}{@render menuButtonFor(true)}{/if}
  {#if !back && alert}
    <a
      class="app-panel-alert"
      href={alertsHref}
      onclick={(event) => onnavigate(event, alertsHref)}
    >
      Alerts, {alert}
    </a>
  {/if}
  <div
    class="app-panel-content"
    data-editing={editing || undefined}
    onfocusin={(event) => {
      if (
        event.target instanceof Element &&
        event.target.matches("input, textarea, select, [contenteditable]")
      )
        editing = true;
    }}
    onfocusout={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null))
        editing = false;
    }}
  >
    {@render children()}
  </div>
</main>
{#if minimized}{@render menuButtonFor(false)}{/if}
