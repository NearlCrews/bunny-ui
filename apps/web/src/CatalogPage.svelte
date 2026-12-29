<script lang="ts">
  import Catalog from "./features/Catalog.svelte";
  import LazyFeature from "./ui/LazyFeature.svelte";

  const loadSources = () => import("./features/sources/SourcesCatalog.svelte");
  const loadVirtualNodes = () =>
    import("./features/sources/VirtualNodesCatalog.svelte");
  const loadStorage = () => import("./features/storage/StorageCatalog.svelte");
  const loadMessages = () =>
    import("./features/messages/MessagesCatalog.svelte");
  const loadAnalysis = () =>
    import("./features/analysis/AnalysisCatalog.svelte");
  const loadRules = () => import("./features/rules/RulesCatalog.svelte");
</script>

<!-- Features cannot import each other, so the application combines their examples. -->
<Catalog>
  {#snippet sourceTransportExample()}<LazyFeature
      id="catalog.sources"
      load={loadSources}
      title="Connection design reference"
    >
      {#snippet children({ default: SourcesCatalog })}<SourcesCatalog
        />{/snippet}
    </LazyFeature><LazyFeature
      id="catalog.virtual-nodes"
      load={loadVirtualNodes}
      title="Virtual node design reference"
    >
      {#snippet children({ default: VirtualNodesCatalog })}<VirtualNodesCatalog
        />{/snippet}
    </LazyFeature><LazyFeature
      id="catalog.storage"
      load={loadStorage}
      title="Storage and history design reference"
    >
      {#snippet children({ default: StorageCatalog })}<StorageCatalog
        />{/snippet}
    </LazyFeature>{/snippet}
  {#snippet ruleExample()}<LazyFeature
      id="catalog.rules"
      load={loadRules}
      title="Rule outcome design reference"
    >
      {#snippet children({ default: RulesCatalog })}<RulesCatalog />{/snippet}
    </LazyFeature>{/snippet}
  {#snippet messageExample()}<LazyFeature
      id="catalog.messages"
      load={loadMessages}
      title="Message design reference"
    >
      {#snippet children({ default: MessagesCatalog })}<MessagesCatalog
        />{/snippet}
    </LazyFeature>{/snippet}
  {#snippet analysisExample()}<LazyFeature
      id="catalog.analysis"
      load={loadAnalysis}
      title="Analysis design reference"
    >
      {#snippet children({ default: AnalysisCatalog })}<AnalysisCatalog
        />{/snippet}
    </LazyFeature>{/snippet}
</Catalog>
