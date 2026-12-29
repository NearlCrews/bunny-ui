<script lang="ts">
  import { onMount, tick } from "svelte";
  import { isPlainClick } from "../../../shared/navigation";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import LinkRow from "../../../ui/LinkRow.svelte";
  import type { MeshState } from "../mesh-state.svelte";
  import type { MeshView } from "../query";
  import { RADIO_TOOLS, type RadioTool, type WorkspaceNode } from "../types";

  let {
    mesh,
    view,
    onvisit,
    node,
    open = $bindable(),
    onexplain,
  }: {
    mesh: MeshState;
    view: MeshView;
    onvisit: (href: string) => void;
    node: WorkspaceNode;
    open: boolean;
    /** Opens a question about this radio. */
    onexplain?: (() => void) | undefined;
  } = $props();

  const rows = $derived<[RadioTool, string][]>([
    [
      "place",
      node.position
        ? node.position.origin === "operator_override"
          ? "Set by hand"
          : "Reported by the radio"
        : "Unknown",
    ],
    ["requests", "Traceroute, position, telemetry, and more"],
    ["connections", "Radios it reported hearing"],
    ...(node.protocol === "meshtastic"
      ? [
          ["routes", "Compare earlier traceroute replies"] as [
            RadioTool,
            string,
          ],
        ]
      : []),
    ["key", "Proves that a direct message is really from it"],
    ["ids", "Link the ID that it had before a reset"],
    ["details", "Exact values, readings, and who hears it"],
  ]);

  onMount(() => {
    const pending = mesh.takeToolFocus(node.id);
    if (!pending) return;
    const active = document.activeElement;
    if (active !== document.body && active !== pending.opener) return;
    open = true;
    void tick().then(() => {
      if (
        document.activeElement !== active &&
        document.activeElement !== document.body
      )
        return;
      document.getElementById(`radio-tool-${pending.tool}`)?.focus();
    });
  });
</script>

<Advanced label="More about this radio" bind:open>
  {#if onexplain}<div>
      <Button onclick={onexplain}>Ask AI about this</Button>
    </div>{/if}
  <ul class="link-rows">
    {#each rows as [tool, detail] (tool)}
      <LinkRow
        id={`radio-tool-${tool}`}
        title={RADIO_TOOLS[tool]}
        {detail}
        href={mesh.toolHref(tool === "connections" ? "map" : view, tool)}
        onnavigate={(event, href) => {
          if (!isPlainClick(event)) return;
          event.preventDefault();
          if (tool === "connections" && view !== "map") onvisit(href);
          else mesh.openTool(tool);
        }}
      />
    {/each}
  </ul>
</Advanced>
