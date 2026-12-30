<script lang="ts">
  import type { HTMLInputAttributes } from "svelte/elements";
  import { matching, type Option } from "../shared/suggest";
  import Icon from "./Icon.svelte";

  let {
    id,
    value = $bindable(""),
    options,
    inputElement = $bindable<HTMLInputElement | undefined>(undefined),
    onkeydown,
    ...rest
  }: Omit<HTMLInputAttributes, "id" | "value" | "list"> & {
    id: string;
    value?: string;
    /** Values to pick from, each with its name. Any other value can be typed. */
    options: readonly Option[];
    inputElement?: HTMLInputElement | undefined;
  } = $props();

  /** A longer list is slow to draw, and nobody reads it. */
  const LIMIT = 50;
  let wanted = $state(false);
  /** The person typed since the list opened, so the text is a search. */
  let typing = $state(false);
  let active = $state(-1);
  let list = $state<HTMLElement>();

  const found = $derived.by(() => {
    if (!wanted) return [];
    const picked = options.some(([item]) => item === value);
    const items = matching(options, picked && !typing ? "" : value);
    return items.length === 1 && items[0]?.[0] === value ? [] : items;
  });
  const shown = $derived(found.slice(0, LIMIT));
  const open = $derived(shown.length > 0);

  function show(search: boolean): void {
    wanted = true;
    typing = search;
    active = -1;
  }

  function pick(option: Option | undefined): void {
    if (option) value = option[0];
    wanted = false;
  }

  function press(
    event: KeyboardEvent & { currentTarget: HTMLInputElement },
  ): void {
    const { key } = event;
    const step = key === "ArrowDown" ? 1 : key === "ArrowUp" ? -1 : 0;
    if (step) {
      event.preventDefault();
      if (!open) show(typing);
      const count = shown.length;
      if (count)
        active =
          active < 0
            ? step > 0
              ? 0
              : count - 1
            : (active + step + count) % count;
    } else if (open && key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      wanted = false;
    } else if (open && key === "Enter" && shown[active]) {
      event.preventDefault();
      pick(shown[active]);
    } else {
      if (key === "Enter") wanted = false;
      onkeydown?.(event);
    }
  }

  // The field and its choices share the visible part of the sheet, including
  // when larger text or the keyboard leaves only part of a row in reach.
  $effect(() => {
    const popup = list;
    const field = inputElement;
    if (!open || !popup || !field) return;
    const panel = field.closest<HTMLElement>(
      "dialog[open], .app-panel-content",
    );
    if (!panel) return;
    const fit = (): void => {
      const frame = panel.getBoundingClientRect();
      const gap = popup.offsetTop - field.offsetHeight;
      const room = Math.max(
        (frame.height - gap) / 2,
        frame.height - field.offsetHeight - gap,
      );
      popup.style.setProperty("--suggest-room", `${room}px`);
      const below = popup.getBoundingClientRect().bottom - frame.bottom;
      if (below > 0) panel.scrollTop += below;
    };
    const observer = new ResizeObserver(fit);
    observer.observe(panel);
    observer.observe(field);
    fit();
    return () => observer.disconnect();
  });

  // Only the list scrolls as a keyboard user moves between its options.
  $effect(() => {
    const option =
      open && active >= 0
        ? document.getElementById(`${id}-option-${active}`)
        : null;
    if (!option || !list) return;
    const item = option.getBoundingClientRect();
    const bounds = list.getBoundingClientRect();
    const top = bounds.top + list.clientTop;
    const bottom = top + list.clientHeight;
    if (item.top < top || item.height >= list.clientHeight)
      list.scrollTop += item.top - top;
    else if (item.bottom > bottom) list.scrollTop += item.bottom - bottom;
  });
</script>

<div class="suggest">
  <input
    {...rest}
    bind:this={inputElement}
    {id}
    type="text"
    autocomplete="off"
    autocapitalize="off"
    spellcheck="false"
    role="combobox"
    aria-autocomplete="list"
    aria-expanded={open}
    aria-controls={open ? `${id}-options` : undefined}
    aria-activedescendant={open && shown[active]
      ? `${id}-option-${active}`
      : undefined}
    {value}
    oninput={(event) => {
      value = event.currentTarget.value;
      show(true);
    }}
    onclick={() => {
      if (!open) show(false);
    }}
    onblur={() => {
      wanted = false;
    }}
    onkeydown={press}
  />
  {#if options.length}<Icon name="down" />{/if}
  {#if open}
    <!-- A press inside must not take the focus, which would close the list. -->
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div
      class="suggest-list"
      bind:this={list}
      onmousedown={(event) => event.preventDefault()}
    >
      <ul id={`${id}-options`} role="listbox" aria-label="Suggestions">
        {#each shown as option, index (index)}
          {const [item, name, given] = $derived(option)}
          {const note = $derived(given ?? (name && name !== item ? item : ""))}
          <!-- svelte-ignore a11y_click_events_have_key_events (the field handles the keys) -->
          <li
            id={`${id}-option-${index}`}
            role="option"
            aria-selected={index === active}
            onclick={() => pick(option)}
          >
            <bdi>{name || item}</bdi>
            {#if note}<bdi class="metadata">{note}</bdi>{/if}
          </li>
        {/each}
      </ul>
      {#if found.length > LIMIT}<p class="metadata">
          {(found.length - LIMIT).toLocaleString()} more. Type to find one.
        </p>{/if}
    </div>
  {/if}
</div>
