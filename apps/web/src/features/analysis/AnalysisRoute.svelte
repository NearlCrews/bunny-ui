<script lang="ts">
  import { untrack } from "svelte";
  import type { Subject } from "../../shared/analysis-api";
  import type {
    AnalysisSession,
    SelectOnMap,
    WorkspaceSource,
  } from "../../shared/analysis-session";
  import { permissionLabels } from "../../shared/permissions";
  import type { Snapshot } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Analysis from "./Analysis.svelte";
  import AnalysisSettings from "./AnalysisSettings.svelte";
  import Facts from "./Facts.svelte";
  import { NOT_LISTED, reveal, scopeOf, viewOf } from "./scope";

  let {
    page,
    title,
    threadId,
    session = $bindable(),
    permissions,
    snapshot,
    source,
    onnavigate,
    onvisit,
    onselect,
    onrule,
    onrecheck,
    onexpired,
  }: {
    page: "analysis" | "facts" | "analysis-settings" | "new-place";
    title: string;
    threadId: string | null;
    session: AnalysisSession;
    permissions: readonly string[];
    snapshot: Snapshot | null;
    /** What the map shows, once it has a result. */
    source: WorkspaceSource | null;
    onnavigate: (event: MouseEvent, path: string) => void;
    onvisit: (path: string, moveFocus?: boolean) => void;
    onselect: SelectOnMap;
    onrule: (template: string, nodeId: string | null) => void;
    /** Asks the server for the permissions again. */
    onrecheck: () => void;
    onexpired: () => void;
  } = $props();

  const settings = $derived(
    page === "analysis-settings" || page === "new-place",
  );
  const needed = $derived(
    settings ? ["admin"] : ["analysis:use", "observe:read"],
  );
  const onreveal = (subject: Subject): string =>
    source
      ? reveal(source, subject, onselect)
      : reveal(
          snapshot ?? { nodes: [], links: [] },
          subject,
          onselect,
          NOT_LISTED,
        );
  const view = $derived(source && viewOf(source));
  // The scope is fixed when the question starts. The map can move on without it.
  $effect(() => {
    if (!session.takeView || !view) return;
    untrack(() => {
      session.scope = scopeOf(view);
      session.takeView = false;
    });
  });
  const allowed = $derived(needed.every((item) => permissions.includes(item)));
</script>

{#if !allowed}
  <section class="panel">
    <h1 id="page-heading" tabindex="-1">{title}</h1>
    <AccessDenied {onrecheck}>
      This page needs an account that can {needed
        .map((name) => permissionLabels[name])
        .join(" and ")}.
    </AccessDenied>
  </section>
{:else if page === "facts"}
  <Facts bind:session {onnavigate} {onreveal} {onexpired} />
{:else if settings}
  <AnalysisSettings
    adding={page === "new-place"}
    canObserve={permissions.includes("observe:read")}
    {onnavigate}
    {onvisit}
    {onexpired}
  />
{:else}
  <Analysis
    {threadId}
    {view}
    look={source?.look ?? null}
    bind:session
    {permissions}
    {onnavigate}
    {onvisit}
    {onreveal}
    {onrule}
    {onexpired}
  />
{/if}
