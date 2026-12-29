<script lang="ts">
  import type { RuleCatalog, RuleTemplate } from "../../shared/rules-api";
  let {
    catalog,
    resume,
    onchoose,
  }: {
    catalog: RuleCatalog;
    resume: boolean;
    onchoose: (template: RuleTemplate | null) => void;
  } = $props();
</script>

<!-- The names say what each one does, so the whole list fits on one page. -->
{#if resume}<p>
    <a class="text-link" href="/rules/new/edit">Continue your unsaved rule</a>
  </p>{/if}
<ul class="link-rows" aria-label="Rule starting points">
  {#each [...catalog.templates, null] as template (template?.id)}
    <li>
      <button type="button" class="link-row" onclick={() => onchoose(template)}>
        <strong>{template?.name ?? "Start from scratch"}</strong>
      </button>
    </li>
  {/each}
</ul>
