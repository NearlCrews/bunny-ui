<script lang="ts">
  import { tick } from "svelte";
  import { packetTypeLabel } from "../../shared/format";
  import { isPlainClick } from "../../shared/navigation";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import FeatureBoundary from "../../ui/FeatureBoundary.svelte";
  import LazyFeature from "../../ui/LazyFeature.svelte";
  import Notice from "../../ui/Notice.svelte";
  import { prepareScene } from "../../rendering/scene";
  import { graphSentence } from "./graph-words";
  import MapOptions from "./MapOptions.svelte";
  import type { PacketView } from "./packets/packet-view.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import OutsideNotice from "./OutsideNotice.svelte";
  import { loadTool } from "./radio/tools";
  import RadioList from "./RadioList.svelte";
  import type { MeshView } from "./query";
  import { RADIO_TOOLS } from "./types";

  const loadLinePage = () => import("./LinePage.svelte");
  const loadQuietMesh = () => import("./QuietMesh.svelte");
  const loadTraffic = () => import("./MeshTraffic.svelte");
  const loadLinkDetails = () => import("./radio/LinkDetails.svelte");
  const loadPacket = () => import("./radio/PacketPage.svelte");
  const loadLinks = () => import("./MeshLinks.svelte");
  const loadRadios = () => import("./AllRadios.svelte");
  const loadRadioPage = () => import("./RadioPage.svelte");

  let {
    mesh,
    packets,
    view,
    title,
    canManage,
    canCommand,
    canSend,
    frozen,
    live,
    onview,
    onvisit,
    onexplain,
    onrefresh,
    onexpired,
  }: {
    mesh: MeshState;
    packets: PacketView;
    view: MeshView;
    title: string;
    canManage: boolean;
    canCommand: boolean;
    canSend: boolean;
    /** The connection is lost, so ages would grow without a reason. */
    frozen: boolean;
    live: string;
    onview: (view: MeshView) => void;
    onvisit: (path: string) => void;
    /** Opens a question about the selection. */
    onexplain?: (() => void) | undefined;
    onrefresh: () => void;
    onexpired: () => void;
  } = $props();

  let page = $state<HTMLDivElement>();
  let optionsOpen = $state(false);
  let detailsOpen = $state(false);
  let listScroll = 0;
  let shown = "";

  const data = $derived(mesh.data);
  const tool = $derived(mesh.selection?.tool);
  const range = $derived(
    mesh.outside ? (mesh.selectionRange ?? data?.range) : data?.range,
  );
  const drawn = $derived(view === "map" || view === "topology");
  const graph = $derived(
    view === "topology" ? prepareScene(mesh.scene, "topology") : null,
  );
  const quiet = $derived(
    (view === "map" || view === "nodes") &&
      data !== null &&
      mesh.activeFilterCount === 0 &&
      !data.nodes.some((node) => !node.own_source_id),
  );
  const notice = $derived(
    mesh.failure || !data
      ? null
      : drawn
        ? (mesh.emptyStates?.canvasNotice ?? null)
        : (mesh.emptyStates?.encryptedNotice ?? null),
  );
  // The page of one object starts at its top, and the list returns to its place.
  $effect.pre(() => {
    const next = mesh.selectionOpen ? (tool ?? "selection") : "";
    const scroller = page?.parentElement;
    if (!scroller || next === shown) return;
    if (!shown) listScroll = scroller.scrollTop;
    shown = next;
    const top = next ? 0 : listScroll;
    void tick().then(() => (scroller.scrollTop = top));
  });
</script>

{#snippet viewLink(target: MeshView, label: string)}
  <a
    class="text-link radio-all"
    href={`/${target}`}
    onclick={(event) => {
      if (!isPlainClick(event)) return;
      event.preventDefault();
      onview(target);
    }}
  >
    {label}
  </a>
{/snippet}

{#snippet updates()}
  <p class="metadata">{live}</p>
  <p><Button onclick={onrefresh}>Refresh now</Button></p>
{/snippet}

<div
  class="mesh-page"
  data-testid="mesh-workspace"
  data-view={view}
  data-cursor={data?.cursor ?? ""}
  data-paused={mesh.paused}
  bind:this={page}
>
  {#if mesh.selectionOpen}
    <div data-testid="mesh-selection">
      {#if mesh.selectionUnavailable || !data}
        <h1 id="mesh-inspector-heading" tabindex="-1">Not in this view</h1>
        <Notice>
          BunnyUI did not find it in this period with these filters.
          {#if mesh.activeFilterCount > 0}<div class="actions">
              <Button onclick={mesh.clearFilters} disabled={mesh.paused}>
                Clear filters
              </Button>
            </div>{/if}
        </Notice>
      {:else}
        {#key `${mesh.selection?.kind}:${mesh.selection?.id}`}
          <FeatureBoundary
            id="core.workspace.inspector"
            title="Details"
            onreload={mesh.reload}
          >
            {#if mesh.node && tool}
              <h1 id="mesh-inspector-heading" tabindex="-1">
                {RADIO_TOOLS[tool]}
              </h1>
              {#if mesh.outside}<OutsideNotice {mesh} />{/if}
              {#key tool}
                <LazyFeature
                  id="core.workspace.radio"
                  load={loadTool[tool]}
                  title={RADIO_TOOLS[tool]}
                >
                  {#snippet children({ default: ToolPage })}
                    {#if data && mesh.node}
                      <div class="radio-tool page-parts page-column">
                        <ToolPage
                          {mesh}
                          {data}
                          {view}
                          {onvisit}
                          node={mesh.node}
                          {frozen}
                          {canManage}
                          {canCommand}
                          {onrefresh}
                          {onexpired}
                        />
                      </div>
                    {/if}
                  {/snippet}
                </LazyFeature>
              {/key}
            {:else if mesh.node}
              <LazyFeature
                id="core.workspace.radio-overview"
                load={loadRadioPage}
                title={mesh.node.name}
              >
                {#snippet children({ default: RadioPage })}
                  {#if mesh.node}
                    <RadioPage
                      {mesh}
                      {packets}
                      {data}
                      {view}
                      node={mesh.node}
                      {frozen}
                      {canManage}
                      {canSend}
                      {canCommand}
                      bind:detailsOpen
                      {onvisit}
                      {onexplain}
                      onconversation={(id) => onvisit(`/messages/${id}`)}
                      {onexpired}
                    />
                  {/if}
                {/snippet}
              </LazyFeature>
            {:else if mesh.link}
              <LazyFeature
                id="core.workspace.line"
                load={loadLinePage}
                title="Connection"
              >
                {#snippet children({ default: LinePage })}
                  {#if data && mesh.link}
                    <LinePage {mesh} {data} link={mesh.link} {frozen}>
                      <Advanced
                        label="Advanced connection details"
                        bind:open={detailsOpen}
                      >
                        {#if detailsOpen}
                          {#if onexplain}<div>
                              <Button onclick={onexplain}>
                                Ask AI about this
                              </Button>
                            </div>{/if}
                          <LazyFeature
                            id="core.workspace.link"
                            load={loadLinkDetails}
                            title="Details"
                          >
                            {#snippet children({
                              default: LinkDetails,
                            })}{#if data && mesh.link && range}
                                <LinkDetails {data} link={mesh.link} {range} />
                              {/if}{/snippet}
                          </LazyFeature>
                        {/if}
                      </Advanced>
                    </LinePage>
                  {/if}
                {/snippet}
              </LazyFeature>
            {:else if mesh.packet}
              <h1 id="mesh-inspector-heading" tabindex="-1">
                {packetTypeLabel(mesh.packet.packet_type)}
              </h1>
              {#if mesh.outside}<OutsideNotice {mesh} />{/if}
              <LazyFeature
                id="core.workspace.packet"
                load={loadPacket}
                title="Details"
              >
                {#snippet children({
                  default: PacketPage,
                })}{#if data && mesh.packet}
                    <PacketPage {data} packet={mesh.packet} {frozen} />
                  {/if}{/snippet}
              </LazyFeature>
            {/if}
          </FeatureBoundary>
        {/key}
      {/if}
    </div>
  {/if}

  <div class="mesh-page-list" hidden={mesh.selectionOpen}>
    {#if quiet && data}
      <LazyFeature
        id="core.workspace.quiet"
        load={loadQuietMesh}
        {title}
        heading
      >
        {#snippet children({ default: QuietMesh })}
          {#if data}
            <QuietMesh {mesh} {data} {frozen} {canManage} {canSend} {onvisit} />
          {/if}
        {/snippet}
      </LazyFeature>
    {:else if view === "map" && data}
      <div id="mesh-node-list-anchor" tabindex="-1">
        <RadioList {mesh} {data} {frozen} onall={() => onview("nodes")} />
      </div>
    {:else}
      <h1 id="page-heading" tabindex="-1">{title}</h1>
    {/if}
    <p class="mesh-query-status" role="status">
      {mesh.paused
        ? "Paused. The map and the lists do not change. BunnyUI still records."
        : !data && mesh.loading
          ? "Loading what your radios heard…"
          : mesh.explicitLoading && data
            ? "Refreshing. You still see the last result."
            : mesh.failure
              ? data
                ? "BunnyUI could not refresh. You still see the last result."
                : "BunnyUI could not load the radios."
              : ""}
    </p>
    {#if mesh.failure}<Notice
        title={data
          ? "BunnyUI could not refresh"
          : "BunnyUI could not load the radios"}
        tone="error"
      >
        {mesh.failure}
        <div class="actions">
          <Button onclick={mesh.retry} disabled={mesh.paused}>Try again</Button>
          {#if mesh.activeFilterCount > 0}<Button
              onclick={mesh.clearFilters}
              disabled={mesh.paused}
            >
              Clear filters
            </Button>{/if}
        </div>
      </Notice>{/if}
    {#if data}
      {#if data.linked_identity}
        <Notice title="Linked IDs are shown together">
          You see the history of these {data.linked_identity.members.length} IDs:
          <ul>
            {#each data.linked_identity.members as id (id)}<li>
                <bdi>
                  {data.nodes.find((item) => item.id === id)?.name ?? id}
                </bdi>
              </li>{/each}
          </ul>
        </Notice>
      {/if}
      {#if notice && !quiet}
        <div class="mesh-workspace-notice" data-empty-kind={notice.kind}>
          <Notice title={notice.title}>
            <p>{notice.body}</p>
            {#if notice.detail}<p class="metadata">{notice.detail}</p>{/if}
            {#if notice.actionKind === "sources" && notice.actionHref}
              <div class="actions">
                <a class="ui-button button-primary" href={notice.actionHref}>
                  {notice.actionLabel ?? "Open Connections"}
                </a>
              </div>
            {:else if notice.actionKind === "clear_filters"}
              <div class="actions">
                <Button onclick={mesh.clearFilters} disabled={mesh.paused}>
                  {notice.actionLabel ?? "Clear filters"}
                </Button>
              </div>
            {/if}
          </Notice>
        </div>
      {/if}

      {#if mesh.activeFilterCount > 0}<div class="mesh-filter-state">
          <span class="metadata">
            Filters: {mesh.activeFilterCount} active
          </span>
          <Button
            variant="quiet"
            onclick={mesh.clearFilters}
            disabled={mesh.paused}
          >
            Clear filters
          </Button>
        </div>{/if}

      {#key view}
        <FeatureBoundary
          id={`core.workspace.${view}.panel`}
          {title}
          onreload={mesh.reload}
        >
          {#if view === "traffic"}
            <LazyFeature
              id="core.workspace.traffic"
              load={loadTraffic}
              {title}
              onreload={mesh.reload}
            >
              {#snippet children({ default: MeshTraffic })}{#if data}
                  <MeshTraffic {mesh} {data} {frozen}>
                    {@render updates()}
                  </MeshTraffic>
                {/if}{/snippet}
            </LazyFeature>
          {:else if view === "links"}
            <LazyFeature
              id="core.workspace.links"
              load={loadLinks}
              {title}
              onreload={mesh.reload}
            >
              {#snippet children({ default: MeshLinks })}{#if data}
                  <MeshLinks {mesh} {data} {frozen}>
                    {#snippet graph()}
                      {@render viewLink("topology", "Show as a graph")}
                    {/snippet}
                    {@render updates()}
                  </MeshLinks>
                {/if}{/snippet}
            </LazyFeature>
          {:else if view !== "map" && !quiet}
            {#if graph?.nodes.length}<p class="metadata">
                {graphSentence(graph)}
              </p>{/if}
            <div id="mesh-node-list-anchor" tabindex="-1">
              <LazyFeature
                id="core.workspace.radios"
                load={loadRadios}
                {title}
                onreload={mesh.reload}
              >
                {#snippet children({ default: AllRadios })}{#if data}
                    <AllRadios {mesh} {data} {frozen} />
                  {/if}{/snippet}
              </LazyFeature>
            </div>
            {#if graph?.nodes.length}{@render viewLink(
                "links",
                "Show as a table",
              )}{/if}
          {/if}
        </FeatureBoundary>
      {/key}
      <!-- An empty mesh has nothing to filter. Traffic and links have their own section. -->
      {#if !quiet && (drawn || view === "nodes")}
        <MapOptions {mesh} bind:open={optionsOpen}>
          {@render updates()}
        </MapOptions>
      {/if}
    {/if}
  </div>
</div>
