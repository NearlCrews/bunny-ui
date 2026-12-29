<script lang="ts">
  import { pluralize } from "../../shared/format";

  let {
    notes,
    attributions,
    shown = 4,
  }: {
    /** The limits of this data come first, and the limits of the method follow. */
    notes: readonly string[];
    attributions: readonly string[];
    shown?: number;
  } = $props();
  const rest = $derived(notes.slice(shown));
  const SITE = "Open-Meteo.com";
</script>

{#if notes.length}
  <section class="analysis-limits" aria-label="Limits of these facts">
    <h3>Limits of these facts</h3>
    <ul>
      {#each notes.slice(0, shown) as note (note)}<li>{note}</li>{/each}
    </ul>
    {#if rest.length}<details>
        <summary>{pluralize(rest.length, "more limit")}</summary>
        <ul>
          {#each rest as note (note)}<li>{note}</li>{/each}
        </ul>
      </details>{/if}
  </section>
{/if}
{#each attributions as text (text)}
  <p class="metadata">
    {#if text.includes(SITE)}{text.slice(0, text.indexOf(SITE))}<a
        href="https://open-meteo.com/"
        target="_blank"
        rel="noreferrer"
      >
        {SITE}
      </a>{text.slice(text.indexOf(SITE) + SITE.length)} License:
      <a
        href="https://creativecommons.org/licenses/by/4.0/"
        target="_blank"
        rel="noreferrer"
      >
        CC BY 4.0
      </a>{:else}{text}{/if}
  </p>
{/each}
