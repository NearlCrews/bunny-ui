<script lang="ts" module>
  /** Strokes on a grid of 16 for icons used only inside the lazy Messages feature. */
  const MESSAGE_PATHS = {
    search: "M7 2.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9M10.4 10.4 13.5 13.5",
    reply: "M6.5 9.5 3 6l3.5-3.5M13 13V9a3 3 0 0 0-3-3H3",
    down: "M8 3v10M4 9l4 4 4-4",
    copy: "M6 6h7v7H6zM3.5 10H3V3h7v.5",
    check: "M3 8.5 6.5 12 13 4.5",
    info: "M8 2a6 6 0 1 0 0 12 6 6 0 0 0 0-12M8 10.5V7.5M8 5.2h.01",
    smile:
      "M8 2a6 6 0 1 0 0 12 6 6 0 0 0 0-12M5.5 9.5c.7.9 1.5 1.3 2.5 1.3s1.8-.4 2.5-1.3M6 6.5h.01M10 6.5h.01",
    close: "M4 4l8 8M12 4l-8 8",
    hash: "M6 2.5 4.5 13.5M11.5 2.5 10 13.5M2.5 6h11M2 10h11",
    person: "M8 2.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M3 13.5a5 5 0 0 1 10 0",
    shield: "M8 2 3 4v4c0 3 2.1 5.1 5 6 2.9-.9 5-3 5-6V4z",
    clock: "M8 2a6 6 0 1 0 0 12 6 6 0 0 0 0-12M8 4.8V8l2.2 1.4",
    alert: "M8 2.2 2.2 12.8h11.6zM8 6v3.2M8 11h.01",
    radio:
      "M4.5 4.5a5 5 0 0 0 0 7M11.5 4.5a5 5 0 0 1 0 7M6.3 6.3a2.5 2.5 0 0 0 0 3.4M9.7 6.3a2.5 2.5 0 0 1 0 3.4M8 8h.01",
  };
  export type MessageIconName = keyof typeof MESSAGE_PATHS;
</script>

<script lang="ts">
  let {
    name,
    size = "default",
  }: { name: MessageIconName; size?: "small" | "default" } = $props();
</script>

<svg
  class={["icon", { "message-icon-small": size === "small" }]}
  viewBox="0 0 16 16"
  fill="none"
  stroke="currentColor"
  stroke-width="1.75"
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden="true"
>
  <path d={MESSAGE_PATHS[name]} />
</svg>
